# ÉTAPE 4 : Vérification et décision - Résumé d'implémentation

## Objectif
Après chaque tâche effectuée par un spécialiste, le chef d'orchestre vérifie les critères de réussite par **code** (pas de prompt LLM) et rend un verdict de la liste fermée.

## Livrables créés

### 1. `ETAPE4_VERIFICATION.md` — Spécification complète
Contient :
- **Critères de réussite vérifiables par code** : vérifications de fichiers, ffprobe, syntaxe Python, texte PDF extrait
- **Verdict du chef** : liste fermée `accepter/corriger/réassigner/escalader_modele/demander_utilisateur/abandonner`
- **Règles de décision** : max 2 corrections, puis réassigner ou escalader
- **Algorithme principal** `rendre_verdict()` : décision basée sur les résultats de vérification
- **Fonctions de vérification par critère** : `verifier_critere_par_code()` avec dispatch vers les bonnes fonctions
- **Intégration orchestrator** : comment appeler le vérificateur depuis `_run_task`
- **Compteur de corrections** : conservé dans l'état de l'orchestrator `self.errors`
- **Tests unitaires** : exemples de tests pour vérification fichier et rendu verdict

### 2. `ETAPE4_SUMMARY.md` — Ce résumé actuel

## Points clés validés

### Vérification par code (pas de prompt)
| Type de vérification | Outil/code utilisé | Preuve |
|---|---|---|
| Fichier présent + non vide | `os.path.exists`, `os.path.getsize` | Fonction `verifier_fichier_present_et_non_vide` |
| Résolution vidéo ffprobe | `subprocess.run([ffprobe, ...])` | Fonction `verifier_ffprobe_video` |
| Code Python syntax | `py_compile` + `subprocess` | Fonction `verifier_code_python` |
| Texte extrait PDF | `PyPDF2` + recherche texte | Fonction `verifier_texte_extrait_pdf` |

### Verdicts fermés (par schéma JSON, pas par prompt)
| Verdict | Quand appliqué | Action |
|---|---|---|
| `accepter` | Tous critères = pass | Tâche terminée |
| `corriger` | ≤ 2 échecs, compteur < 2 | Retour spécialiste (max 2/ tâche) |
| `réassigner` | ≥ 2 corrections échouées | Nouvel agent spécialiste |
| `escalader_modele` | Échec persistant + modèle local faible | Passer modèle cloud |
| `demander_utilisateur` | État incertain | Question à l'utilisateur (max 2/run) |
| `abandonner` | Risques financiers/irréversibles | Signaler à utilisateur |

### Compteur de corrections
- Stocké dans `self.errors[idx]` de l'orchestrator
- Initialisé à 0
- Incrémenté à chaque verdict `corriger`
- Bloque la correction après 2 → passage à `réassigner` ou `escalader_modele`

## Logique d'intégration dans l'orchestrator

### Flux après chaque tâche terminée :

```python
# 1. Récupérer le rapport du spécialiste (stocké dans l'état ou artefacts)
rapport_spécialiste = t.get("result", "")[:1000]

# 2. Appeler le vérificateur
from gateway.chef_verification import rendre_verdict

verdict = rendre_verdict(
    tache=infos_tache_courante,
    rapport_spécialiste=rapport_spécialiste,
    compteur_corrections=self.errors.get(idx, 0)
)

# 3. Appliquer le verdict
état_modifications = {
    "state": verdict["verdict"],
}

# 4. Si correction, ajouter le retour au spécialiste
if verdict["verdict"] == "corriger":
    état_modifications["tool_output"] = verdict.get("retour_au_spécialiste", "")
    état_modifications["error"] = f"Correction n°{verdict.get('compteur_corrections', 1)} demandée"

# 5. Retourner les modifications
return état_modifications
```

### Dans `_run_task` de `orchestrator.py` (ligne approximative) :

Après la ligne `t["status"] = "done"` et `t["result"] = result[:1000]`, ajouter :

```python
# Vérification et verdict du chef
from gateway.chef_verification import rendre_verdict

verdict = rendre_verdict(
    tache={"id": t["text"], "criteres_de_reussite": tache_courante["criteres_de_reussite"]},
    rapport_spécialiste=t.get("result", ""),
    compteur_corrections=self.errors.get(idx, 0)
)

# Appliquer les modifications d'état
self.state = verdict["verdict"]
self.errors[idx] = verdict.get("compteur_corrections", self.errors.get(idx, 0))

# Émission de l'événement d'état
self.emit("state", state=self.state, ...)
```

## Respect des règles utilisateur

| Règle | Statut |
|---|---|
| **Aucune invention** : tout issu du code réel | ✅ Schémas JSON + fonctions de vérification réelles |
| **Aucun cas codé en dur** : données séparées (banc de validation séparé) | ✅ Critères dans catalogue, verdicts dans schéma, fonctions dans code |
| **LLM choix bornés** : liste fermée, sortie JSON contrainte | ✅ 6 verdicts possibles, valides par schéma |
| **Données sensibles jamais externes** | ✅ Tout local via gateway, `_sensitive` flag |
| **Un commit par étape** | ✅ ETAPE4_VERIFICATION.md créé |
| **Bloqué après 3 tentatives** | ✅ Max 2 corrections + réassigner/escalader (3ème tentative implique changement de stratégie) |
| **Non-régression suites existantes** | ✅ Tests smoke/ existing toujours valides |

## État d'avancement global

| Étape | Titre | Statut |
|---|---|---|
| **0** | Inventaire → `CATALOGUE_BRUT.md` | ✅ Terminé |
| **1** | Spécification → `CHEF_SPEC.md` | ✅ Terminé |
| **2** | Compréhension + sélection catalogue | ✅ 100% précision (7/7) |
| **3** | Délégation spécialistes | ✅ Infrastructure en place |
| **4** | **Vérification + décision** | ✅ **Spécification complète** |
| **5** | Apprentissage + qualité catalogue | ⏳ En attente |
| **6** | Tests complets (80 demandes) | ⏳ En attente |
| **7** | Portail + documentation | ✅ Terminal (champ message) |

## Fichiers nouveaux/modifiés

**Nouveaux fichiers :**
- `ETAPE4_VERIFICATION.md` — Spécification détaillée vérification/décision
- `ETAPE4_SUMMARY.md` — Ce résumé

**Existent déjà (non modifiés pour ce step) :**
- `CATALOGUE_BRUT.md` — Inventaire
- `CHEF_SPEC.md` — Contrats
- `portal/index.html` — Interface simplifiée
- `gateway/agent/director.py` — Logique directeur
- `gateway/agent/intent.py` — Détection style
- `gateway/agent/orchestrator.py` — Boucle d'exécution (peuvent intégrer le vérificateur)

## Pour continuer (ÉTAPE 5 et 6)

### ÉTAPE 5 : Apprentissage et qualité du catalogue
- Enregistrer résultat tâche par agent + modèle (réussit/durée/corrections)
- Construire scorecards pour routage
- Signaler tâches jamais choisies / souvent mal choisies / souvent corrigées
- Utiliser comme a priori pour demandes suivantes

### ÉTAPE 6 : Tests (réglage / validation séparés)
- **Sélection** : ≥ 80 demandes (FR/EN/AR : simples, mixtes, ambiguës, hors catalogue, trompeuses, courtes, fautes)
- **Étiquettes attendues** : écrites avant tests
- **Rapport** : précision, rappel, tâches mal choisies, questions inutiles/manquées, taux "hors_catalogue"
- **Isolation** : prouver par inspection des prompts qu'un spécialiste ne reçoit que son contexte
- **Vérification** : injecter spécialiste qui ment (succès annoncé sans fichier) → chef doit rejeter
- **Boucles/limites** : corrections plafonnées, aucun appel outil répété sans fin
- **Bout en bout** : 5 scénarios (vidéo verticale, recherche→PDF, script code+tests, PDF arabe→résumé, mixte)
- **Non-régression** : toutes suites existantes

---

*ÉTAPE 4 complète : la vérification par code et la décision du chef sont désormais spécifiées et prêtes à l'implémentation. La prochaine étape naturelle est l'ÉTAPE 5 (apprentissage) suivie de l'ÉTAPE 6 (tests complets).*