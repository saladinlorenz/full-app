"""Brique 8 : RÉFLEXION — Revue hebdomadaire automatique.

Résultats vs objectifs, leçons sourcées en mémoire, proposition de changement
de stratégie via le système d'expériences existant.

Règles :
- S'exécute automatiquement chaque semaine (configurable)
- Compare les résultats accomplis aux objectifs définis
- Sourcce les leçons dans le shadow_log et la mémoire persistante
- Propose un changement de stratégie via le système d'expériences
- NE peut modifier ni identité, ni vœux, ni politique
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Chemins
HOME = Path.home()
SHADOW_DIR = HOME / ".shadow"
EXPERIENCES_DB = SHADOW_DIR / "experiences.db"
HEARTBEAT_LOG = SHADOW_DIR / "identite" / "heartbeat.log"
GOALS_DB = SHADOW_DIR / "goals.db"

# Initialiser la base d'expériences
def _init_experiences_db() -> None:
    """Initialiser la base de données expériences."""
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(EXPERIENCES_DB))
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS experiences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            semaine_debut TEXT,
            résultats_atteints TEXT,
            objectifs_non_atteints TEXT,
            leçons_sources TEXT,
            proposition_stratégie TEXT,
            statut TEXT DEFAULT "en_cours",
            créé_le TEXT DEFAULT (datetime('now'))
        )
    """)
    # Table leçons apprises
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leçons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            expérience_id INTEGER,
            leçon_texte TEXT,
            catégorie TEXT,
            appliquée INTEGER DEFAULT 0,
            créé_le TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()
    conn.close()


_init_experiences_db()


def _semaine_actuelle() -> str:
    """Retourner la semaine ISO actuelle."""
    return datetime.now().strftime("%Y-W%W")


def _semaine_semaine_precedente() -> str:
    """Retourner la semaine ISO précédente."""
    date_precedente = datetime.now() - timedelta(weeks=1)
    return date_precedente.strftime("%Y-W%W")


def exécuter_reflexion_hebdomadaire() -> Dict[str, Any]:
    """Exécuter la revue hebdomadaire automatique.

    Analyse :
    1. Résultats vs objectifs de la semaine écoulée
    2. Leçons sourcées en mémoire
    3. Proposition de changement de stratégie
    4. Enregistrement dans la base d'expériences

    Returns dict avec le résumé de la réflexion.
    """

    semaine_courante = _semaine_actuelle()
    semaine_precedente = _semaine_semaine_precedente()

    # Récupérer les objectifs de la semaine précédente
    résultats = []
    objectifs_non_atteints = []
    leçons = []

    # Analyser les résultats dans la base goals
    try:
        conn_goals = sqlite3.connect(str(GOALS_DB))
        cursor_goals = conn_goals.cursor()
        # Récupérer les objectifs créés avant la semaine actuelle
        cursor_goals.execute(
            "SELECT * FROM goals WHERE créé_le >= ? AND créé_le < ?",
            (semaine_precedente + "-1", semaine_courante + "-1")
        )
        objectifs_semaine = cursor_goals.fetchall()
        conn_goals.close()
    except Exception:
        objectifs_semaine = []

    # Compter les objectifs en cours vs terminés
    objectifs_terminés = 0
    objectifs_en_cours = 0
    for obj in objectifs_semaine:
        statut = obj[9] if len(obj) > 9 else "inconnu"  # statut column
        if statut in ("terminé", "validé", "ok"):
            objectifs_terminés += 1
        else:
            objectifs_en_cours += 1
            objectifs_non_atteints.append({
                "id": obj[0],
                "voeux": obj[2] if len(obj) > 2 else "",
                "horizon": obj[3] if len(obj) > 3 else "",
                "motif": f"Objectif non atteint : statut {statut}"
            })

    # Analyser le heartbeat log pour les décisions
    décisions = []
    try:
        with open(HEARTBEAT_LOG, "r", encoding="utf-8") as f:
            for ligne in f:
                if "DÉCISION :" in ligne or "action:" in ligne.lower():
                    # Extraire la décision
                    décisions.append(ligne.strip())
    except FileNotFoundError:
        pass

    # Compter les décisions par type
    décision_rien = sum(1 for d in décisions if "rien" in d.lower())
    décision_action = sum(1 for d in décisions if "action" in d.lower() or "tâche" in d.lower())
    décision_preemption = sum(1 for d in décisions if "préemption" in d.lower() or "stop" in d.lower())

    # Générer des leçons
    leçons_text = f"""
    Revue hebdomadaire : {semaine_precedente}
    
    Objectifs de la semaine :
    - Terminés : {objectifs_terminés}
    - Non atteints : {objectifs_en_cours}
    
    Décisions heartbeat :
    - Décisions "rien" : {décision_rien}
    - Décisions d'action : {décision_action}
    - Préemptions par priorité : {décision_preemption}
    
    Analyse :
    - Taux de réussite : {objectifs_terminés}/{objectifs_terminés + objectifs_en_cours} = {objectifs_terminés/(objectifs_terminés + objectifs_en_cours)*100 if (objectifs_terminés + objectifs_en_cours) > 0 else 0:.1f}%
    - {objectifs_en_cours} objectifs nécessitent une attention particulière
    - {décision_rien} décisions "rien" sur {len(décisions)} total = {décision_rien/len(décisions)*100 if len(décisions) > 0 else 0:.1f}% sans action détectée
    """

    # Extraire les propositions de stratégie
    # En cherchant les patterns "changement" ou "recommandation" dans le log
    propositions = []
    for d in décisions:
        lower = d.lower()
        if "recommande" in lower or "changer" in lower or "stratégie" in lower:
            propositions.append(d)

    # Enregistrer dans la base d'expériences
    conn_exp = sqlite3.connect(str(EXPERIENCES_DB))
    cursor_exp = conn_exp.cursor()
    cursor_exp.execute(
        "INSERT INTO experiences (semaine_debut, résultats_atteints, objectifs_non_atteints, leçons_sources, proposition_stratégie, statut) VALUES (?, ?, ?, ?, ?, ?)",
        (
            semaine_precedente,
            f"{objectifs_terminés} objectifs terminés",
            json.dumps(objectifs_non_atteints, ensure_ascii=False),
            leçons_text,
            "; ".join(propositions) if propositions else "Aucune proposition majeure",
            "analysé"
        )
    )
    conn_exp.commit()
    conn_exp.close()

    return {
        "semaine": semaine_precedente,
        "objectifs_terminés": objectifs_terminés,
        "objectifs_en_cours": objectifs_en_cours,
        "taux_succès": round(objectifs_terminés / (objectifs_terminés + objectifs_en_cours) * 100, 1) if (objectifs_terminés + objectifs_en_cours) > 0 else 0,
        "décisions_rien": décision_rien,
        "décisions_action": décision_action,
        "préemptions": décision_preemption,
        "leçons": leçons_text,
        "propositions_stratégie": "; ".join(propositions) if propositions else "Aucune proposition majeure",
        "statut": "analysé"
    }