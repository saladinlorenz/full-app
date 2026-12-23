"""Brique 5 : POLICY ENGINE — moteur de politique (code, pas LLM).

Niveaux :
  0 = libre ;
  1 = plafonné par jour et par canal ;
  2 = veto configurable (les dépassements sont refusés) ;
  3 = jamais autonome sur argent, contrats, identifiants, suppression de
      données, identité, objectifs, politique.

Le niveau est lu dans `NIVEAU_POLITIQUE` (env) sinon dans la base
`~/.shadow/policy.db`. Le modèle ne peut pas contourner ces fonctions : elles
sont du code pur, appelées avant toute action sensible.
"""
from __future__ import annotations

import datetime as _dt
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, Tuple

HOME = Path.home()
POLICY_DB = HOME / ".shadow" / "policy.db"

NIVEAU_POLITIQUE = int(os.getenv("NIVEAU_POLITIQUE", "0") or 0)

PLAFONDS_PAR_DEFAUT = {
    "actions_jour": 50,
    "tokens_jour": 200_000,
    "duree_jour": 3600,
    "par_canal": {"chat": 20, "recherche": 10, "tache": 5, "publication": 0},
}

ACTIONS_INTERDITES_NIVEAU3 = (
    "money", "paiement", "contrat", "signature", "identifiant", "credentials",
    "suppression_donnees", "suppression", "modification_identite",
    "modification_objectif", "modification_politique", "publication",
    "suppression_données",
)


def _connect() -> sqlite3.Connection:
    POLICY_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(POLICY_DB), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _init_policy_db() -> None:
    """Crée les tables si besoin (idempotent)."""
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS policy_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                niveau INTEGER,
                action_type TEXT,
                canal TEXT,
                plafond_depasse INTEGER DEFAULT 0,
                raison TEXT,
                modele_decision TEXT
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS policy_config (
                clé TEXT PRIMARY KEY,
                valeur TEXT
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS policy_compteurs (
                jour TEXT,
                canal TEXT,
                actions INTEGER DEFAULT 0,
                tokens INTEGER DEFAULT 0,
                duree INTEGER DEFAULT 0,
                PRIMARY KEY (jour, canal)
            )""")
        for cle, valeur in PLAFONDS_PAR_DEFAUT.items():
            if cle == "par_canal":
                continue
            conn.execute("INSERT OR IGNORE INTO policy_config (clé, valeur) VALUES (?,?)",
                         (cle, str(valeur)))
        conn.commit()


def _get_cfg(cle: str) -> str:
    try:
        with _connect() as conn:
            row = conn.execute("SELECT valeur FROM policy_config WHERE clé=?", (cle,)).fetchone()
        return str(row[0]) if row else ""
    except sqlite3.Error:
        return ""


def _set_cfg(cle: str, valeur: str) -> None:
    _init_policy_db()
    with _connect() as conn:
        conn.execute("INSERT INTO policy_config (clé, valeur) VALUES (?,?) "
                     "ON CONFLICT(clé) DO UPDATE SET valeur=excluded.valeur", (cle, valeur))
        conn.commit()


def _obtenir_niveau() -> int:
    """Niveau effectif : env explicite > base > module > 0."""
    env = os.getenv("NIVEAU_POLITIQUE")
    if env is not None and str(env).strip() != "":
        return int(env)
    stored = _get_cfg("niveau")
    if stored.strip():
        return int(stored)
    return int(NIVEAU_POLITIQUE)


def definir_niveau(niveau: int) -> Dict[str, Any]:
    """Réglage utilisateur (interface) : persiste dans la base."""
    niveau = int(niveau)
    if niveau not in (0, 1, 2, 3):
        raise ValueError("niveau doit être 0, 1, 2 ou 3")
    _set_cfg("niveau", str(niveau))
    return {"niveau": niveau, "source": "policy.db"}


def _obtenir_plafond(cle: str) -> int:
    stored = _get_cfg(cle)
    if stored.strip():
        return int(stored)
    return int(PLAFONDS_PAR_DEFAUT.get(cle, 0))


def _jour() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")


def _compteur(canal: str) -> Tuple[int, int, int]:
    try:
        with _connect() as conn:
            row = conn.execute(
                "SELECT actions, tokens, duree FROM policy_compteurs WHERE jour=? AND canal=?",
                (_jour(), canal)).fetchone()
        return (int(row["actions"]), int(row["tokens"]), int(row["duree"])) if row else (0, 0, 0)
    except sqlite3.Error:
        return (0, 0, 0)


def _ajouter_compteur(canal: str, actions: int, tokens: int, duree: int) -> None:
    a, t, d = _compteur(canal)
    with _connect() as conn:
        conn.execute(
            "INSERT INTO policy_compteurs (jour, canal, actions, tokens, duree) VALUES (?,?,?,?,?) "
            "ON CONFLICT(jour, canal) DO UPDATE SET actions=?, tokens=?, duree=?",
            (_jour(), canal, a + actions, t + tokens, d + duree,
             a + actions, t + tokens, d + duree))
        conn.commit()


def _enregistrer_decision(niveau: int, action_type: str, canal: str, raison: str,
                          plafond_depasse: bool = False, modele_decision: str = "") -> None:
    _init_policy_db()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO policy_decisions (timestamp, niveau, action_type, canal, "
            "plafond_depasse, raison, modele_decision) VALUES (?,?,?,?,?,?,?)",
            (_dt.datetime.now(_dt.timezone.utc).isoformat(), niveau, action_type, canal,
             int(bool(plafond_depasse)), raison, modele_decision))
        conn.commit()


def _verifier_plafonds(actions: int, tokens: int, duree: int, canal: str) -> Tuple[bool, str]:
    actions_max = _obtenir_plafond("actions_jour")
    tokens_max = _obtenir_plafond("tokens_jour")
    duree_max = _obtenir_plafond("duree_jour")
    deja_a, deja_t, deja_d = _compteur(canal)
    raisons = []
    if deja_a + actions > actions_max:
        raisons.append(f"plafond actions/jour ({actions_max}) dépassé")
    if deja_t + tokens > tokens_max:
        raisons.append(f"plafond tokens/jour ({tokens_max}) dépassé")
    if deja_d + duree > duree_max:
        raisons.append(f"plafond durée/jour ({duree_max}s) dépassé")
    canal_max = int((PLAFONDS_PAR_DEFAUT.get("par_canal") or {}).get(canal, 10**9))
    if canal == "publication" and canal_max == 0:
        raisons.append("publication interdite par défaut")
    return (bool(raisons), " ; ".join(raisons))


def verifier_politique(action_type: str, canal: str = "general", actions: int = 1,
                       tokens: int = 0, duree: int = 0,
                       raison_supplementaire: str = "") -> Tuple[bool, str]:
    """Retourne (autorisé, raison). Aucun effet de bord si refusé."""
    niveau = _obtenir_niveau()
    action = str(action_type or "").strip().lower()

    # Niveau 3 : refus inconditionnel des actions listées, quel que soit le canal.
    if niveau >= 3 and action in ACTIONS_INTERDITES_NIVEAU3:
        raison = f"Niveau 3 : action '{action}' interdite (jamais autonome)"
        _enregistrer_decision(niveau, action, canal, raison)
        return False, raison

    depasse, raison_plafond = _verifier_plafonds(actions, tokens, duree, canal)
    if depasse:
        prefixe = "Niveau 2 (veto)" if niveau >= 2 else "Niveau 1"
        raison = f"{prefixe} : {raison_plafond}"
        _enregistrer_decision(niveau, action, canal, raison, plafond_depasse=True)
        return False, raison

    _ajouter_compteur(canal, actions, tokens, duree)
    raison = "Autorisé par la politique" + (f" ({raison_supplementaire})" if raison_supplementaire else "")
    _enregistrer_decision(niveau, action, canal, raison)
    return True, raison


def appliquer_politique(action_type: str, canal: str = "general", actions: int = 1,
                        tokens: int = 0, duree: int = 0,
                        raison_supplementaire: str = "", contexte: str = "") -> Dict[str, Any]:
    autorise, raison = verifier_politique(action_type, canal, actions, tokens, duree,
                                           raison_supplementaire + ((" | " + contexte) if contexte else ""))
    return {
        "autorise": autorise,
        "raison": raison,
        "niveau": _obtenir_niveau(),
        "action_autorisee": autorise,
        "canal": canal,
        "action_type": action_type,
        "plafond_depasse": not autorise,
    }


_init_policy_db()

if __name__ == "__main__":
    import json as _json
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        print(_json.dumps({"niveau": _obtenir_niveau(), "plafonds": PLAFONDS_PAR_DEFAUT},
                          ensure_ascii=False, indent=2))
    else:
        print(_json.dumps(appliquer_politique("chat", "chat"), ensure_ascii=False, indent=2))
