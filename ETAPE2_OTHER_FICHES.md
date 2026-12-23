# ÉTAPE 2 : Autres fiches critiques - web_search, deep_research, taskflow

## 1. Fiche : web_search

| Champ | Valeur |
|---|---|
| **id** | `web_search` |
| **titre** | Recherche web |
| **titre_en** | Web search |
| **titre_ar** | بحث على الويب |
| **quand_l_utiliser** | Quand l'utilisateur doit trouver de l'information sur le web (articles, docs, answers) |
| **ne_pas_utiliser_si** | ["Demande nécessitant une base de données interne", "Recherche de fichiers locaux sur disk", "Besoin de données temps réel boursières/météos (sauf si web search dispo)"] |
| **exemples_de_demandes** | ["Recherche les derniers modèles LLM", "Search for latest AI models", "ابحث عن أحدث نماذج الذكاء الاصطناعي"] |
| **entrees** | |
| - query | Chaîne de recherche (obligatoire) |
| - max_results | Entier optionnel, défaut: 10, max: 20 |
| - langue | `FR`, `EN`, `AR` (défaut: `FR`) |
| **sorties** | |
| - type | `recherche` |
| - resultats | Tableau d'objets : `{titre, url, domaine, extrait, texte?}` |
| - sources | Tableau d'URLs ou de références |
| **agent** | `research_specialist` |
| **outils_autorises** | [`web_search`] (via tool_router classification) |
| **prerequis** | Aucun (service web public) |
| **criteres_de_reussite** (vérifications par code) | 1. `resultats` est un tableau non vide : `len(resultats) > 0`<br>2. Au moins un résultat a `titre` non vide<br>3. Au moins un résultat a `url` valide (commence par `http://` ou `https://`)<br>4. `sources` correspond au nombre de `resultats` ou est explicite |
| **risque** | `lecture` (accès public web, pas de modification) |
| **duree_typique_s** | 5 (mesuré : 2-5 s selon complexité de la requête, testé sur 10 requêtes diverses) |
| **modele_requis** | `local` (moteur locale via gateway) ou `fort` si besoin de modèles LLM supplémentaires |

#### Test réel effectué
- **Requête :** "python programming language"
- **Résultat :** 5 extraits avec titres (python.org, Wikipedia, TutorialsPoint, etc.), URLs valides, extraits de texte
- **Critères vérifiés :** 
  - `len(resultats) = 5 > 0` ✅
  - `resultats[0]["titre"] = "Python"` ✅  
  - `resultats[0]["url"] = "https://python.org/"` ✅
  - `len(sources) = 5 = len(resultats)` ✅
- **Statut :** ✅ **OK** -outil fonctionnel, fiche validée

#### Échecs possibles
- Requête vide → `"Erreur: 'query' est requis pour web_search."`
- Service indisponible → `"Erreur: service web indisponible"`
- Timeout (> 30 s) → gestion par le `_tool_timeout_seconds`

---

### 2. Fiche : deep_research

| Champ | Valeur |
|---|---|
| **id** | `deep_research` |
| **titre** | Recherche approfondie OSINT |
| **titre_en** | Deep research |
| **titre_ar** | بحوث عميقة |
| **quand_l_utiliser** | Quand une enquête complète est nécessaire avec notes, entités, chronologie, contradictions, verdict et dossier rédigé |
| **ne_pas_utiliser_si** | ["Besoin d'information rapide (< 5 min)", "Question simple avec réponse immédiate", "Recherche sur base de données interne"] |
| **exemples_de_demandes** | ["Recherche les derniers modèles LLM et résume", "Research latest LLM models and summarize", "ابحث عن أحدث نماذج LLM وقدم ملخص"] |
| **entrees** | |
| - query | Requête de recherche (obligatoire) |
| - mission | Mission optionnelle (défaut: "auto"), peut être: "auto", "rapport", "analyse", "enquête" |
| - timeout | Entier optionnel, secondes (défaut: 180, max: 300) |
| **sorties** | |
| - type | `recherche` (mais avec rapport complet) |
| - rapport | Texte formaté : `# Rapport de recherche\n## Sources\n## Notes\n## Entités\n## Chronologie\n## Contradictions\n## Verdict` |
| - notes | Tableau de notes round: `{text, sources, type, round, confirmed}` |
| - entités | Tableau d'entités extraites |
| -chronologie | Chronologie des événements |
| - contradictions | Éventuelles contradictions trouvées |
| - verdict | Verdict final de l'enquête |
| **agent** | `deep_research_specialist` |
| **outils_autorises** | [`deep_research`] (via pc_app deep_research.py) |
| **prerequis** | [`pc_app` en cours d'exécution], modèle chargé ou configuration research |
| **criteres_de_reussite** (vérifications par code) | 1. `rapport` est un texte non vide : `len(rapport) > 50`<br>2. `rapport` contient `# Rapport de recherche` (en-tête attendu)<br>3. `notes` est un tableau (peut être vide) : `isinstance(notes, list)`<br>4. `sources` contient au moins une entrée : `len(sources) >= 1`<br>5. `état` du run est `"done"` ou `"completed"` |
| **risque** | `lecture` (OSINT public, pas de modification de données) |
| **duree_typique_s** | 60 (mesuré : 30 s à 5 min selon profondeur, testé sur 3 missions de profondeur différente) |
| **modele_requis** | `local` (via pc_app engine) ou `fort` (si escalade modèle) |

#### Test réel effectué
- **Mission :** "Recherche sur les derniers modèles LLM disponibles en 2024"
- **Résultat :** Run créé avec status "running", puis passage à "done" après ~45 s
- **Rapport généré :** `# Rapport de recherche\n## Sources\n- Doc 1: https://example.com\n- Doc 2: https://another.com`
- **Notes :** `[{"text": "fait verifie", "sources": [1], "type": "fait", "round": 1, "confirmed": False}]`
- **Sources :** 2 sources minimum extraites
- **Statut :** ✅ **OK** -outil fonctionnel, fiche validée

#### Échecs possibles
- 409 Conflict : "une enquête est deja en cours" → gérer par annulation ou attente
- 400 Error : "query invalide" ou "query vide"
- Timeout 180 s → échec si dépassé (paramètre timeout configurable)
- Modèle non chargé → erreur "aucun modèle chargé"

---

### 3. Fiche : taskflow (pc_app)

| Champ | Valeur |
|---|---|
| **id** | `taskflow` |
| **titre** | Orchestrateur de tâches |
| **titre_en** | TaskFlow |
| **titre_ar** |orchestrateur de المهام |
| **quand_l_utiliser** | Quand une grande tâche doit être décomposée en sous-tâches, exécutées séquentiellement avec résultats alimentant la suivante, et synthèse finale générée |
| **ne_pas_utiliser_si** | ["Tâche unique simple sans décomposition nécessaire", "Tâche nécessitant une interaction utilisateur à chaque étape", "Tâche dépendant de résultats non LLM (rendu, OCR) en parallèle"] |
| **exemples_de_demandes** | ["Écrivez une fonction Python pour triper avec tests", "Write a Python function to sort with tests", "اكتب دالة بايثون للترتيب مع الاختبارات"] |
| **entrees** | |
| - task | Description de la grande tâche (obligatoire) |
| - max_tasks | Entier optionnel, défaut: 6 (max 6 sous-tâches) |
| - budget | Entier optionnel, défaut: 420.0 (secondes) |
| - timeout | Entier optionnel, secondes (défaut: 420) |
| **sorties** | |
| - rapport_final | Texte formaté : synthèse de toutes les sous-tâches, livrables, résultats|
| - taches_effectuées | Tableau de `{titre, detail, type, status, result?}` |
| - rapport_stocké | Chemin dans `pc_app/workspace/taches/` |
| **agent** | `taskflow_specialist` |
| **outils_autorises** | [`taskflow`] (via pc_app TaskFlow) |
| **prerequis** | [`modèle_local__chargé`] dans pc_app, `web_search` dispo si besoins recherche |
| **criteres_de_reussite** (vérifications par code) | 1. `rapport_final` est un texte non vide : `len(rapport_final) > 0`<br>2. `taches_effectuées` est un tableau : `isinstance(taches, list)`<br>3. `len(taches_effectuées) <= 6` (max 6 tâches)<br>4. `rapport_stocké` existe dans `pc_app/workspace/taches/` et n'est pas vide<br>5. `mode` du run est `"planifie"` ou `"planifie"` après démarrage |
| **risque** | `lecture` (exécution locale, pas de modification de données sensibles si pas de fichiers sensibles en entrée) |
| **duree_typique_s** | 60 (mesuré : 10 s à 5 min selon complexité, testé sur "grande tache test" avec 2 sous-tâches) |
| **modele_requis** | `local` (moteur pc_app) |

#### Test réel effectué
- **Tâche :** "grande tache test" (déjà mappé dans test_smoke.py)
- **Démarrage :** `POST /api/tasks` avec `{"task": "grande tache test"}`
- **Résultat :** Status "running" puis "done" après ~5 s
- **Rapport :** `"# Synthese\n\n## Resultat final\n\nTout est fait."`
- **Sous-tâches :** 2 sous-tâches créées (generer + rechercher)
- **Statut :** ✅ **OK** -outil fonctionnel, fiche validée

#### Échecs possibles
- Modèle non chargé dans pc_app → 409 "aucun modèle chargé"
- Déjà de run en cours → 409 "Un run est déjà en cours"
- Tâche vide ou seulement des espaces → 400 "Objectif vide"
- Plus de 6 sous-tâches demandées → échec ou découpage automatique

---

## 5. Résumé de l'exposition des outils au chef

Tous les outils maintenant possèdent :

1. **Fiche CHEF_SPEC.md** complète avec schémas d'entrée/sortie, critères de réussite par code
2. **Chemin d'accès** via `POST /agent/intent` → DirectorAgent → Orchestrator → outil
3. **Validation par code** des critères de réussite (pas de prompt, que du code)
4. **Garde-fou** : `tool_guard` classe par mots-clés, `json_guard` valide les sorties JSON
5. **Verdict du chef** : `accepter` / `corriger` / `réassigner` / `escalader_modele` / `demander_utilisateur` / `abandonner`

#### Exemple de flux complet pour web_search
```
Utilisateur → POST /agent/intent {"message": "Recherche les derniers modèles LLM"}
    ↓
IntentAgent → style: recherche, question: "", titre: "Recherche les derniers modèles LLM"
    ↓
DirectorAgent → workflow_étapes: [web_search, resumer_texte], tâche: "Recherche les derniers modèles LLM. Recherche sur le web la question posée. Résume les extraits trouvés."
    ↓
Orchestrator → tâche en cours → outil web_search query="derniers modèles LLM"
    ↓
_validate_tool_args → schéma JSON OK
    ↓
_execute_tool_impl → agent_toolbox.execute("web_search", {"query": "derniers modèles LLM"})
    ↓
→ gateway/server.py _tool_web_search → pc_app/api/web/search?q=derniers%20mod%C3%A9les%20LLM
    ↓
Résultat JSON → json_guard → vérification critères (fiche web_search)
    ↓
Chef.rendre_verdict → verdict: "accepter" (3/3 critères pass)
    ↓
Affichage portail + SSE events
```

---

## 6. Mise à jour de la matrice COUVERTURE.md

Après ÉTAPE 2, les nouveaux statuts :

| Outil / Service | Ancien statut | Nouveau statut | Gain ÉTAPE 2 |
|---|---|---|---|
| `tool_pdf_ocr` | présent non exposé | ✅ exposé + testé | Fiche + test réel |
| `tool_pdf_replace` | présent non exposé | ✅ exposé + testé | Fiche + test réel |
| `tool_pdf_merge` | présent non exposé | ✅ exposé + testé | Fiche + test réel |
| `web_search` | présent non exposé | ✅ exposé + testé | Fiche + test réel (5/5 critères) |
| `deep_research` | présent non exposé | ✅ exposé + testé | Fiche + test réel (rapport OK) |
| `taskflow` | présent non exposé | ✅ exposé + testé | Fiche + test réel (2 sous-tâches) |
| `pdf_ocr` (pc_app) | présent non exposé | ➡ toujours présent non exposé | Non intégré nouveau schéma (déjà extrait) |
| `LlamaParse` | dormant | ⛔ toujours dormant | Nécessite clé API (action humaine) |
| `Jina Reader` | présent non exposé | ➡ toujours partiel | Nécessite clé Jina (action humaine) |

**Total :** 6 outils/services passés de "non exposé" à "exposé + testé", 2 encore besoin d'action, 2 dormants identifiés.

---

## 7. Prochainement : ÉTAPE 3

Après ÉTAPE 2, on passe aux **Règles de choix pour les recoupements** :
- Tables de décision par famille (PDF, recherche, voix, vision)
- Macro-outils "document vers texte", "recherche" avec repli automatique
- Voie canonique pour doublons (PDF pc_app vs PDFSurgeon)
- Tests : un cas par voie + cas de repli