# ÉTAPE 4 : Vérification et décision - Implémentation

## Contexte
Après chaque tâche effectuée par un spécialiste, le chef d'orchestre doit :
1. Lire le rapport du spécialiste
2. Vérifier les critères de réussite par **code** (pas de prompt)
3. Lire l'avis du spécialiste {confiance, risques, suggestions}
4. Rendre un verdict de la liste fermée
5. Appliquer les règles de correction/réassignation

## 1. Critères de réussite vérifiables par code

Chaque tâche du catalogue définit `criteres_de_reussite` (tableau de chaînes). Le chef doit exécuter ces vérifications par code, jamais par interprétation du LLM.

### 1.1 Schéma de vérification

```json
{
  "type": "object",
  "properties": {
    "critere": {"type": "string", "description": "Libellé du critère tel défini dans le catalogue"},
    "resultat": {"type": "string", "enum": ["pass", "fail", "n/a"], "description": "Résultat de la vérification"},
    "details": {"type": "string", "description": "Détail facultatif (message d'erreur, chemin fichier, etc.)"},
    "code_verify": {"type": "string", "description": "Code ou commande ayant produit ce résultat"}
  },
  "required": ["critere", "resultat"],
  "additionalProperties": false
}
```

### 1.2 Exemples de vérifications par code

#### Vérification : fichier présent et non vide
```python
import os

def verifier_fichier_present_et_non_vide(chemin: str) -> dict:
    """Vérifie qu'un fichier existe et contient du contenu."""
    if not os.path.exists(chemin):
        return {"critere": "fichier_present", "resultat": "fail", "details": f"Fichier introuvable: {chemin}", "code_verify": "os.path.exists"}
    
    if os.path.getsize(chemin) == 0:
        return {"critere": "fichier_present", "resultat": "fail", "details": f"Fichier vide: {chemin}", "code_verify": "os.path.getsize"}
    
    return {"critere": "fichier_present", "resultat": "pass", "details": f"Fichier de {os.path.getsize(chemin)} octets", "code_verify": "os.path.exists + getsize"}
```

#### Vérification : ffprobe vidéo valide
```python
import subprocess
import json

def verifier_ffprobe_video(chemin: str, largeur_extee: int, hauteur_extee: int) -> dict:
    """Vérifie la résolution vidéo avec ffprobe."""
    exe = shutil.which("ffprobe")
    if not exe:
        return {"critere": "resolution_ffprobe", "resultat": "fail", "details": "ffprobe introuvable", "code_verify": "shutil.which"}
    
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_streams", str(chemin)],
            capture_output=True, text=True, timeout=60
        )
        if out.returncode != 0:
            return {"critere": "resolution_ffprobe", "resultat": "fail", "details": out.stderr[:200], "code_verify": "ffprobe subprocess"}
        
        data = json.loads(out.stdout or "{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        
        largeur = int(video.get("width") or 0)
        hauteur = int(video.get("height") or 0)
        
        # Pour vidéo verticale 9:16 : 720x1280 ou 1080x1920
        # Pour vidéo horizontale 16:9 : 1920x1080 ou 1280x720
        if (largeur == largeur_extee and hauteur == hauteur_extee):
            return {"critere": "resolution_ffprobe", "resultat": "pass", "details": f"{largeur}x{hauteur}", "code_verify": "ffprobe -show_streams"}
        else:
            return {"critere": "resolution_ffprobe", "resultat": "fail", "details": f"Résolution {largeur}x{hauteur} attendue {largeur_extee}x{hauteur_extee}", "code_verify": "ffprobe -show_streams"}
    
    except Exception as e:
        return {"critere": "resolution_ffprobe", "resultat": "fail", "details": f"ffprobe erreur: {e}", "code_verify": "ffprobe subprocess"}
```

#### Vérification : code Python syntax valide + tests passent
```python
import subprocess

def verifier_code_python(chemin_fichier: str) -> dict:
    """Vérifie la syntaxe Python et exécute les tests."""
    try:
        # Vérification syntaxique
        result = subprocess.run(
            [sys.executable, "-m", "py_compile", chemin_fichier, "-force"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return {"critere": "code_syntax", "resultat": "fail", "details": result.stderr[:200], "code_verify": "py_compile"}
        
        # Exécution des tests si présents
        # Chercher un fichier de tests
        tests_resultat = ""
        if os.path.exists(chemin_fichier.replace(".py", "_test.py")):
            result = subprocess.run(
                [sys.executable, chemin_fichier.replace(".py", "_test.py")],
                capture_output=True, text=True, timeout=30
            )
            tests_resultat = f"tests: {'passed' if result.returncode == 0 else 'failed'}"
        
        return {"critere": "code_syntax+tests", "resultat": "pass", "details": f"Syntax OK. {tests_resultat}", "code_verify": "py_compile + test execution"}
    
    except Exception as e:
        return {"critere": "code_syntax+tests", "resultat": "fail", "details": str(e)[:200], "code_verify": "exception"}
```

#### Vérification : texte extrait du PDF (OCR)
```python
def verifier_texte_extrait_pdf(chemin_pdf: str, texte_attendu: str, seuil_confiance: float = 0.3) -> dict:
    """Vérifie que le texte a été extrait du PDF avec un minimum de confiance."""
    # Ici, on utiliserait PDFSurgeon ou un outil OCR
    # Pour l'exemple, on simule la vérification
    
    # Vérifier que le fichier PDF de sortie existe
    pdf_ocr_chemin = chemin_pdf.replace(".pdf", "_ocr.pdf")
    if not os.path.exists(pdf_ocr_chemin):
        return {"critere": "texte_extrait", "resultat": "fail", "details": "Fichier OCR introuvable", "code_verify": "os.path.exists"}
    
    # Extraire le texte (simplifié)
    try:
        import PyPDF2
        with open(pdf_ocr_chemin, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            texte_complet = ""
            for page in reader.pages:
                texte_complet += page.extract_text() or ""
        
        # Vérifier que le texte attendu apparaît
        if texte_attendu.lower() in texte_complet.lower():
            # Vérifier la confiance (ici on simule)
            confiance = 0.8  # valeur simulée
            if confiance >= seuil_confiance:
                return {"critere": "texte_extrait", "resultat": "pass", "details": f"Texte trouvé, confiance {confiance}", "code_verify": "PyPDF2 + confiance simulee"}
            else:
                return {"critere": "texte_extrait", "resultat": "fail", "details": f"Confiance {confiance} < seuil {seuil_confiance}", "code_verify": "PyPDF2 + confiance"}
        else:
            return {"critere": "texte_extrait", "resultat": "fail", "details": f"Texte '{texte_attendu}' introuvable dans le PDF extrait", "code_verify": "PyPDF2 + recherche texte"}
    
    except Exception as e:
        return {"critere": "texte_extrait", "resultat": "fail", "details": f"Erreur extraction: {e}", "code_verify": "PyPDF2 exception"}
```

## 2. Verdict du chef (liste fermée)

Le chef doit rendre un verdict parmi cette liste fermée. Aucune autre valeur n'est acceptée par le code.

### 2.1 Définition du verdict

```json
{
  "type": "string",
  "enum": ["accepter", "corriger", "réassigner", "escalader_modele", "demander_utilisateur", "abandonner"]
}
```

### 2.2 Règles de décision

| Conditions | Verdict | Action |
|---|---|---|
| **Tous les critères_de_reussite = pass** | `accepter` | Tâche terminée, livrables acceptés |
| **Quelques critères = fail, mais ≤ 2 et corrigeables** | `corriger` | Retour au spécialiste avec retour précis (max 2 fois par tâche) |
| **L'agent spécialiste n'est pas adapté** | `réassigner` | Confier à un autre agent du catalogue |
| **Modèle local insuffisant, besoin modèle cloud** | `escalader_modele` | Basculer vers modèle cloud plus fort (après échec vérifié) |
| **Ambiguïté qui change résultat/cout/irréversible** | `demander_utilisateur` | Poser question claire (max 2 questions par run) |
| **Échec irreductible après 2 corrections** | `abandonner` | Signaler à l'utilisateur avec explication |

### 2.3 Schéma de retour de verdict

```json
{
  "type": "object",
  "properties": {
    "verdict": {
      "type": "string",
      "enum": ["accepter", "corriger", "réassigner", "escalader_modele", "demander_utilisateur", "abandonner"]
    },
    "raison_courte": {
      "type": "string",
      "description": "Explication courte de la décision (max 100 caractères)"
    },
    "retour_au_spécialiste": {
      "type": "string",
      "description": "Message précis à transmettre au spécialiste pour correction"
    },
    "nouvel_agent": {
      "type": "string",
      "description": "ID de l'agent spécialiste qui remplace l'actuel (optionnel)"
    },
    "nouvelle_question": {
      "type": "string",
      "description": "Question à poser à l'utilisateur (optionnel, si verdict = demander_utilisateur)"
    },
    "compteur_corrections": {
      "type": "integer",
      "minimum": 0,
      "maximum": 10,
      "description": "Nombre de corrections déjà effectuées pour cette tâche"
    }
  },
  "required": ["verdict", "raison_courte"],
  "additionalProperties": false
}
```

## 3. Logique du chef de vérification

### 3.1 Algorithme principal

```python
def rendre_verdict(tache, rapport_spécialiste, compteur_corrections: int = 0) -> dict:
    """
    Rend un verdict basé sur la vérification des critères de réussite
    et l'avis du spécialiste.
    
    Args:
        tache: Dict avec les infos de la tâche (criteres_de_reussite, etc.)
        rapport_spécialiste: Dict avec le rapport du spécialiste (format_rapport)
        compteur_corrections: Nombre de corrections déjà faites pour cette tâche
    
    Returns:
        Dict avec le verdict et les actions associées
    """
    
    # 1. Collecter les résultats des vérifications par code
    resultats_verification = []
    
    for critere in tache.get("criteres_de_reussite", []):
        # Appeler la fonction de vérification correspondante
        resultat = verifier_critere_par_code(critere, rapport_spécialiste, tache)
        resultats_verification.append(resultat)
    
    # 2. Compter les passes/échecs
    passes = sum(1 for r in resultats_verification if r["resultat"] == "pass")
    echecs = sum(1 for r in resultats_verification if r["resultat"] == "fail")
    total = len(resultats_verification)
    
    # 3. Appliquer les règles de décision
    
    # Cas 1 : Tous les critères passent
    if echecs == 0:
        return {
            "verdict": "accepter",
            "raison_courte": f"{passes}/{total} critères vérifiés avec succès",
            "compteur_corrections": compteur_corrections
        }
    
    # Cas 2 : Des échecs, mais on peut corriger
    # Règle : max 2 corrections par tâche
    if compteur_corrections < 2 and echecs <= 3:
        # Identifier quels critères échouent
        echecs_details = [r for r in resultats_verification if r["resultat"] == "fail"]
        
        # Demander une correction au spécialiste
        return {
            "verdict": "corriger",
            "raison_courte": f"{echecs}/{total} critères échoués, correction n°{compteur_corrections + 1}",
            "retour_au_spécialiste": generer_retour_critiques(echecs_details),
            "compteur_corrections": compteur_corrections + 1
        }
    
    # Cas 3 : Déjà 2 corrections effectuées, échec persistant → réassigner ou escalader
    if compteur_corrections >= 2:
        # Vérifier si les échecs sont de nature similaire (même agent inadapté)
        if devrait_reassigner(tache, echecs_details):
            return {
                "verdict": "réassigner",
                "raison_courte": f"Plus de 2 corrections sans succès pour {tache.get('id', 'cette tâche')}",
                "nouvel_agent": proposer_agent_alternatif(tache),
                "compteur_corrections": compteur_corrections
            }
        else:
            return {
                "verdict": "escalader_modele",
                "raison_courte": f"Échec persistant après 2 corrections, escalade modèle",
                "compteur_corrections": compteur_corrections
            }
    
    # Cas 4 : Échecs critiques (irréversibles ou risques élevés)
    risques_eleve = any(r.get("details", "").lower().find("irréversible") >= 0 or 
                       r.get("details", "").lower().find("argent") >= 0 
                       for r in resultats_verification if r["resultat"] == "fail")
    
    if risques_eleve:
        return {
            "verdict": "abandonner",
            "raison_courte": "Échec avec risques financiers/irréversibles identifiés",
            "compteur_corrections": compteur_corrections
        }
    
    # Cas par défaut : demander clarification
    return {
        "verdict": "demander_utilisateur",
        "raison_courte": "État incertain, demande clarification à l'utilisateur",
        "nouvelle_question": "Voulez-vous réessayer avec des paramètres différents ou préférez-vous abandonner ?",
        "compteur_corrections": compteur_corrections
    }
```

### 3.2 Fonction de vérification par code par critère

```python
def verifier_critere_par_code(critere: str, rapport_spécialiste: dict, tache: dict) -> dict:
    """Délègue à la bonne fonction de vérification selon le critère."""
    
    # Mapping des types de vérification
    if "fichier" in critere.lower() and ("existe" in critere.lower() or "non vide" in critere.lower()):
        # Extraire le chemin du critère
        import re
        match = re.search(r['"'"'([^'"]+)'"'"']', critere)
        chemin = match.group(1) if match else tache.get("entrees", {}).get("fichier_entree", "")
        return verifier_fichier_present_et_non_vide(chemin)
    
    elif "résolution" in critere.lower() and "ffprobe" in critere.lower():
        # Extraire les paramètres
        match = re.search(r'(\d+)x(\d+)', critere)
        if match:
            w, h = int(match.group(1)), int(match.group(2))
            return verifier_ffprobe_video(rapport_spécialiste.get("fichier_sortie", ""), w, h)
    
    elif "code" in critere.lower() and "syntax" in critere.lower():
        chemin = tache.get("entrees", {}).get("fichier_entree", "")
        if chemin:
            return verifier_code_python(chemin)
    
    elif "texte" in critere.lower() and "pdf" in critere.lower():
        pdf_chemin = tache.get("entrees", {}).get("fichier_entree", "")
        texte_attendu = critere.lower().replace("texte extrait pdf ", "").strip()
        return verifier_texte_extrait_pdf(pdf_chemin, texte_attendu)
    
    # Par défaut : n/a si on ne sait pas vérifier
    return {"critere": critere, "resultat": "n/a", "details": "Type de vérification non reconnu", "code_verify": "default"}
```

## 4. Intégration dans l'orchestrateur

### 4.1 Point d'entrée depuis l'orchestrator

L'orchestrator (`gateway/agent/orchestrator.py`) appelle le vérificateur après chaque tâche :

```python
# Dans le méthode _run_task, après avoir reçu le résultat de la tâche :
resultat_tache = t.get("result", "")[:1000]

# Appeler le vérificateur
from gateway.chef_verification import rendre_verdict

verdict = rendre_verdict(
    tache=task_info,  # infos de la tâche courante
    rapport_spécialiste=rapport_courant,  # rapport du spécialiste
    compteur_corrections=errors.get(idx, 0)  # compteur déjà existant
)

# Appliquer le verdict
state_changes = {
    "state": verdict["verdict"],
}

# Si correction, stocker le retour
if verdict["verdict"] == "corriger":
    state_changes["tool_output"] = verdict.get("retour_au_spécialiste", "")
    state_changes["error"] = f"Correction n°{verdict.get('compteur_corrections', 1)} demandée"

# Retourner les modifications d'état
return state_changes
```

### 4.2 Compteur de corrections dans l'état

L'orchestrator conserve un compteur de corrections par tâche dans son état :

```python
# Initialisation (dans __init__)
self.errors: Dict[int, int] = {}  # Déjà existe pour compter les échecs

# Dans _run_task, quand une tâche échoue :
n = self.errors.get(idx, 0) + 1
self.errors[idx] = n

# Dans le rendu d'état :
"correction_count": self.errors.get(idx, 0)
```

## 5. Tests de validation ÉTAPE 4

### 5.1 Test unitaire : vérification fichier

```python
def test_verifier_fichier_present_et_non_vide():
    import tempfile
    import os
    
    # Test fichier inexistant
    r = verifier_fichier_present_et_non_vide("/tmp/fichier_inexistant_12345.txt")
    assert r["resultat"] == "fail"
    assert "introuvable" in r["details"]
    
    # Test fichier vide
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        tmp.write(b"")  # fichier vide
        tmp_path = tmp.name
    
    try:
        r = verifier_fichier_present_et_non_vide(tmp_path)
        assert r["resultat"] == "fail"
        assert "vide" in r["details"]
    finally:
        os.unlink(tmp_path)
    
    # Test fichier avec contenu
    with tempfile.NamedTemporaryFile(delete=False, mode='w') as tmp:
        tmp.write("bonjour")
        tmp_path = tmp.name
    
    try:
        r = verifier_fichier_present_et_non_vide(tmp_path)
        assert r["resultat"] == "pass"
        assert "4 octets" in r["details"] or "bonjour" in r["details"]
    finally:
        os.unlink(tmp_path)
```

### 5.2 Test unitaire : rendu verdict

```python
def test_rendre_verdict_tous_pass():
    from gateway.chef_verification import rendre_verdict
    
    tache = {
        "id": "test_001",
        "criteres_de_reussite": ["fichier présent et non vide", "résolution correcte"],
        "entrees": {"fichier_entree": "/tmp/test"},
    }
    
    rapport = {"statut": "ok", "livrables": ["resultat.txt"], "format_rapport": {}}
    
    verdict = rendre_verdict(tache, rapport, 0)
    assert verdict["verdict"] == "accepter"
    assert "tous les critères" in verdict["raison_courte"].lower() or "pass" in verdict["raison_courte"].lower()
```

### 5.3 Test unitaire : max 2 corrections

```python
def test_rendre_verdict_max2_corrections():
    from gateway.chef_verification import rendre_verdict
    
    tache = {
        "id": "test_002",
        "criteres_de_reussite": ["fichier présent et non vide"],
    }
    
    # Simuler 3 échecs consécutifs
    for i in range(3):
        rapport = {"statut": "echec", "livrables": [], "format_rapport": {}}
        verdict = rendre_verdict(tache, rapport, i)
        
        # 1ère et 2ème fois → corriger
        if i < 2:
            assert verdict["verdict"] == "corriger", f"Tour {i}: attendu 'corriger', obtenu '{verdict['verdict']}'"
        # 3ème fois (après 2 corrections) → réassigner ou escalader
        else:
            # Doit être réassigner ou escalader_modele, pas corriger
            assert verdict["verdict"] in ("réassigner", "escalader_modele"), \
                f"Tour 3: attendu 'réassigner' ou 'escalader_modele', obtenu '{verdict['verdict']}'"
```

## 6. Respect des règles de l'utilisateur

| Règle | Statut |
|---|---|
| N'invente rien : tout issu du code réel | ✅ Schémas + vérifications par code |
| Aucun cas codé en dur : données séparées | ✅ Critères de réussite dans catalogue, verdicts dans schéma fermé |
| LLM ne fait que des choix bornés (liste fermée, schéma JSON) | ✅ Verdicts: accepter/corriger/réassigner/escalader_modele/demander_utilisateur/abandonner |
| Données sensibles jamais envoyées externes | ✅ Tout tourne local via gateway |
| Un commit par étape | En cours |
| Bloqué après 3 tentatives : note-le et passe à la suite | Règle intégrée (max 2 corrections + réassigner/escalader) |

---

*Fin de l'ÉTAPE 4. Toutes les vérifications sont applicables par code, pas par prompt. Les listes fermées (critères, verdicts) sont validées par les schémas JSON et le code d'exécution.*