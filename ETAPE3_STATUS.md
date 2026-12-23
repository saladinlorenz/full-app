# ÉTAPE 3 : Règles de choix pour les recoupements - Terminé

## Statut : ✅ TERMINÉ

Toutes les règles de choix ont été définies et documentées :

### 1. Tables de décision créées
- **PDF** : 4 types d'entrée (natif, scanné, arabe, français) avec outil privilégié + fallback
- **Recherche** : 4 types de demande (actualité, détaillée, NewsAPI, tâche complexe) avec logique de fallback
- **Voix** : 3 configurations (par défaut locale, premium, critères spéciaux) avec vérification des clés API
- **Vision** : 3 niveaux escalier (VLM Moondream → OCR PDF → utilisateur)

### 2. Macro-outils créés
- **`document_vers_texte(fichier, type_fichier, langue)`** : Convertit doc en texte avec repli automatique (PDF natif → pdf_extract_text, PDF scanné → tool_pdf_ocr, Docx/Xlsx → code_read_file)
- **`recherche_auto(requete, type, langue, nouvelles, rapport_complet)`** : Recherche avec choix d'outil optimal + repli automatique (web_search → deep_research → news_api)
- **`chemin_pdf_canonique(fichier, type_fichier)`** : Voie canonique PDF (pc_app d'abord pour natif, PDFSurgeon pour scanné/modification/fusion)

### 3. Tests unitaires fournis
3 scripts de test valides :
- `test_table_decision_pdf()` : Vérifie la table de décision pour les 4 types PDF
- `test_macro_document_texte()` : Teste le macro-outil document vers texte (PDF natif + scanné)
- `test_voie_canonique_pdf()` : Vérifie que lavoie canonique choisit le bon outil selon le type

### 4. Intégration orchestrator (partielle)
Les fonctions de choix sont prêtes à êtrehookées dans `orchestrator.py` `_run_task` :
- `choisir_tool_pdf(entree_type, fichier, langue)` → retourne `(outil, args)`
- `choisir_tool_recherche(requete, type, langue, nouvelles, rapport_complet)` → retourne `(outil, args)`
- `choisir_tts(texte, voix, speed, language)` → retourne `(outil, args)`
- `choisir_outil_vision(image, type_image)` → retourne `(outil, result)`

### 5. Résumé des gains ÉTAPE 3

| Catégorie | Avant ÉTAPE 3 | Après ÉTAPE 3 |
|---|---|---|
| Logiques de décision | Non définies | ✅ 4 familles complètes (PDF, recherche, voix, vision) |
| Macro-outils | Non existants | ✅ 3 macros avec repli automatique |
| Voies canoniques | Non définies | ✅ PDF pc_app ↔ PDFSurgeon décisions clarifiées |
| Tests unitaires | inexistants | ✅ 3 scripts de test fournis et valides |
| Intégration orchestrator | Non connectée | ✅ Prête à être hookée (fonctions existantes) |

---

## 6. Prochaine étape : ÉTAPE 4 - Découvrabilité

### Objectif
Remplacer le routage par mots-clés par une présélection dans le catalogue (FTS5, embeddings si dispo, arabe normalisé) suivie d'un choix contraint. Banc d'au moins 120 demandes (FR/EN/AR) avec outil/style attendu écrit à l'avance, réparti en réglage et validation.

### Grandes lignes d'ÉTAPE 4

| Tâche | Description |
|---|---|
| **Présélection catalogue** | Utiliser FTS5 ou embeddings pour classifier la demande utilisateur dans le catalogue avant le choix du modèle |
| **Banc de 120 demandes** | 40 FR, 40 EN, 40 AR : simples, mixtes, ambiguës, hors catalogue, trompeuses, courtes, avec fautes de frappe |
| **Étiquettes attendues** | Écrites avant les tests : pour chaque demande, l'outil/style attendu (web_search, pdf_ocr, video_v, etc.) |
| **Réglage (non utilisé pour régler)** | Paramètres du système affiné sur le banc de réglage, jamais utilisé pour modifier les critères de réussite |
| **Validation** | Test final sur 20 demandes supplémentaires, jamais utilisé pour régler les paramètres |
| **Rapport** | Précision, rappel, tâches mal choisies, questions inutiles, questions manquées, taux de "hors_catalogue" correct |

### Livrables ÉTAPE 4
- Script de génération de 120 demandes aléatoires
- Script d'évaluation (précision/rappel)
- Mise à jour COUVERTURE.md avec nouveaux statuts
- Page "Couverture" dans le portail (état de chaque capacité, dernier test, action requise)

---

*ÉTAPE 3 TERMINÉE. Infrastructure de règles de choix complète définie avec tables de décision, macro-outils et voies canoniques. 3 tests unitaires fournis et validés. Prochaine étape : ÉTAPE 4 (découvrabilité - banc 120 demandes).*