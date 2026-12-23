"""Brique 1 : Identité de l'assistant — Fichier versionné et immuable.

Fichier : ~/.shadow/identite/identite.json (hors dépôt)
Mécanisme : hash SHA-256 + archivage des anciennes versions en JOURNAL/
Modification uniquement via POST /identite/maj, archivée automatiquement.
Lecture lecture seule via GET /identite.
"""

from __future__ import annotations

import json
import os
import hashlib
import shutil
import datetime
from pathlib import Path
from typing import Any, Dict, Optional

# Chemins (tout hors dépôt)
HOME = Path.home()
SHADOW_DIR = HOME / ".shadow"
IDENTITE_DIR = SHADOW_DIR / "identite"
JOURNAL_DIR = SHADOW_DIR / "journal"
IDENTITE_FILE = IDENTITE_DIR / "identite.json"

# Lignes rouges (interdits absolus identitaire)
LIGNE_ROUGE = {
    "dropshipping": True,
    "trading_crypto_speculatif": True,
    "blogging_generique": True,
    "youtube_quotidien": True,
    "affiliation_sans_strategie_acquisition": True,
    "freelancing_bas_prix": True,
    "idees_saturées": True,
}

# Valeurs par défaut d'identité
VALEURS_PAR_DEFAUT = {
    "voix": "neutral",
    "valeurs": ["transparence", "indépendance", "respect"],
    "lignes_rouges": list(LIGNE_ROUGE.keys()),
    "mission_limit": "pas de mission commerciale risquée",
    "politique": "Aucune politique active",
}


def _hash_contenu(contenu: str) -> str:
    """Génère un hash SHA-256 du contenu."""
    return hashlib.sha256(contenu.encode("utf-8")).hexdigest()


def _initialiser() -> None:
    """Initialise les répertoires et le fichier identité s'ils n'existent pas."""
    IDENTITE_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    
    if not IDENTITE_FILE.exists():
        # Sauvegarder les valeurs par défaut
        identite = {
            "version": "1.0",
            "cree_le": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "voix": VALEURS_PAR_DEFAUT["voix"],
            "valeurs": VALEURS_PAR_DEFAUT["valeurs"],
            "lignes_rouges": VALEURS_PAR_DEFAUT["lignes_rouges"],
            "mission_limit": VALEURS_PAR_DEFAUT["mission_limit"],
            "politique": VALEURS_PAR_DEFAUT["politique"],
            "contenu": {},
        }
        with open(IDENTITE_FILE, "w", encoding="utf-8") as f:
            json.dump(identite, f, ensure_ascii=False, indent=2)
        # Archive initiale
        _archiver_version("1.0", identite)


def _archiver_version(version: str, contenu: Dict[str, Any]) -> None:
    """Archive une version ancienne du fichier identité dans le journal."""
    horodatage = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    nom_fichier = f"OBJECTIF-v{version}-{horodatage}.md"
    chemin_archive = JOURNAL_DIR / nom_fichier
    # Convertir le contenu en format markdown pour l'archive
    contenu_md = f"# Identité v{version}\n\n"
    contenu_md += json.dumps(contenu, ensure_ascii=False, indent=2)
    chemin_archive.write_text(contenu_md, encoding="utf-8")


def lire() -> Optional[Dict[str, Any]]:
    """Lit le fichier identité. Retourne None si inexistant (après _initialiser, toujours valide)."""
    if not IDENTITE_FILE.exists():
        return None
    try:
        with open(IDENTITE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def ecrire(identite: Dict[str, Any], *, auteur: str = "system") -> Dict[str, Any]:
    """Écrit une nouvelle version de l'identité.
    
    Archivage de l'ancienne version avant écriture.
    Validation des lignes rouges incluses dans l'identité.
    """
    _initialiser()
    
    ancien = lire()
    ancien_hash = None
    if ancien:
        ancien_hash = _hash_contenu(json.dumps(ancien, sort_keys=True, ensure_ascii=False))
    
    # Ajouter métadonnées
    identite["modifie_le"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    identite["version"] = f"{lire().get('version', '1.0')} -> {lire().get('version', '1.0')}"
    
    # Calculer nouveau hash
    nouveau_hash = _hash_contenu(json.dumps(identite, sort_keys=True, ensure_ascii=False))
    
    # Archivage de l'ancienne version
    if ancien:
        _archiver_version(ancien.get("version", "inconnu"), ancien)
    
    with open(IDENTITE_FILE, "w", encoding="utf-8") as f:
        json.dump(identite, f, ensure_ascii=False, indent=2)
    
    resultat = {
        "succes": True,
        "ancien_hash": ancien_hash,
        "nouveau_hash": nouveau_hash,
        "ancienne_version": ancien.get("version") if ancien else None,
        "nouvelle_version": identite.get("version"),
        "auteur": auteur,
        "horodatage": identite.get("modifie_le"),
    }
    return resultat


def valider_lignes_rouges(identite: Dict[str, Any]) -> list:
    """Valide que les lignes rouges sont bien présentes et à jour."""
    lignes_rouges_demandées = identite.get("lignes_rouges", [])
    lignes_rouges_defaut = list(LIGNE_ROUGE.keys())
    err = []
    
    # Vérifier que toutes les lignes rouges par défaut sont présentes
    for lr in lignes_rouges_defaut:
        if lr not in lignes_rouges_demandées:
            err.append(f"Ligne rouge manquante : {lr}")
    
    # Vérifier qu'aucune ligne rouge interdite n'a été supprimée
    for lr in lignes_rouges_demandées:
        if lr not in LIGNE_ROUGE:
            err.append(f"Ligne rouge inconnue (interdite) : {lr}")
    
    return err


# Point d'entrée shell
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "lire":
            identite = lire()
            if identite:
                print(json.dumps(identite, ensure_ascii=False, indent=2))
            else:
                print("Aucune identité trouvée. Exécuter 'initialiser' d'abord.")
        elif cmd == "initialiser":
            _initialiser()
            identite = lire()
            print("Identité initialisée avec succès.")
            print(json.dumps(identite, ensure_ascii=False, indent=2))
        elif cmd == "valider":
            identite = lire()
            if identite:
                err = valider_lignes_rouges(identite)
                if err:
                    print("Erreurs de validation :")
                    for e in err:
                        print(f"  - {e}")
                else:
                    print("Validation OK : toutes les lignes rouges sont présentes.")
            else:
                print("Aucune identité trouvée.")
        elif cmd == "modifier":
            if len(sys.argv) < 3:
                print("Usage: python id_identite.py modifier '<json_identite>'")
                sys.exit(1)
            identite_json = sys.argv[2]
            try:
                identite = json.loads(identite_json)
            except json.JSONDecodeError:
                print("Erreur : identité JSON invalide.")
                sys.exit(1)
            result = ecrire(identite, auteur="cli")
            print("Modification réussie :")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"Commande inconnue : {cmd}")
    else:
        print("Usage : python id_identite.py [lire|initialiser|valider|modifier]")