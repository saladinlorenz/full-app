# ÉTAPE 2 : Services et outils manquants - Statut

## Objectif
Exposer chaque capacité marquée "présent mais non exposé" ou "non testée" dans COUVERTURE.md comme outil avec schéma complet, et terminer les branchements connus.

## État des lieux à partir de COUVERTURE.md

### 86 items en "présent mais non exposé"
| Catégorie | Count | Actions requises |
|---|---|---|
| Outils registry (gateway) | 33 | Fiches CHEF_SPEC.md + exposition via /agent/intent |
| Outils PDF | 4 | Fiches + tests réels |
| Outils vidéo/studio | 18 | Fiches + rendu de référence |
| Outils pc_app | 5 | Intégration schémas CHEF_SPEC.md |
| Outils coderr | 4 | Documentation + fiches |
| Styles vidéo | 7 | Fiches détajà créées en ÉTAPE 1 (COUVERTURE_ETAPE1.md) |
| Services integ. | 11 | 6 dormants (clés API), 5 exposés non testés |

### 6 items "dormants" (action humaine)
| Service | Pourquoi | Action requise |
|---|---|---|
| LlamaParse | Nécessite clé API + activation | Acheter/obtenir clé, tester |
| Jina Reader | Nécessite clé Jina | Obtenir clé gratuite, tester |
| Jina Rerank | Nécessite clé Jina + config | Même chose |
| Jina Embeddings | Nécessite clé Jina | Même chose |
| NewsAPI | Nécessite clé NewsAPI | S'inscrire sur newsapi.org |
| Connecteurs | Configuration config.yaml | Modifier config.yaml avec valeurs réelles |

## Priorisation pour ÉTAPE 2

### Priorité 1 (critique - utilisées par le chef d'orchestre)
1. **web_search** - Déjà dans registry, mais besoin fiche CHEF_SPEC.md complète
2. **deep_research** - Même chose, plus tests d'intégration
3. **pdf_ocr** - Outil PDF crucial, besoin fiche + test réel
4. **pdf_replace_text** - Même chose
5. **pdf_merge** - Même chose
6. **video_render** - Rendu vidéo, besoin fiche + tests

### Priorité 2 (importants mais secondaires)
7. **taskflow** - Orchestrateur pc_app, besoin intégration schéma
8. **code_agent** (coderr) - Agent code, besoin documentation + fiche
9. **tts_premium** / **tts_voices** - Synthèse vocale, besoin test si compte piper dispo
10. **social_providers/status/schedule** - Postiz, besoin connexion OAuth

### Priorité 3 (services dormants - besoin action humaine)
11. **LlamaParse** - Clé API nécessaire
12. **Jina Reader/Rerank/Embeddings** - Clés Jina nécessaires
13. **NewsAPI** - Compte nécessaire
14. **Connecteurs** - Config.yaml à compléter

## Livrables attendus pour ÉTAPE 2

### 1. Fiches CHEF_SPEC.md pour chaque outil manquant
Chaque fiche suit le schéma de CHEF_SPEC.md avec :
- id, titre, quand_l_utiliser, ne_pas_utiliser_si, exemples_de_demandes
- entrées (schéma JSON)
- sorties (schéma JSON + fichiers)
- agent (attribué)
- outils_autorisés (3-5 max)
- prerequis
- critères_de_reussite (vérifications exécutables par code)
- risque (lecture/écriture_réversible/irréversible/argent)
- duree_typique_s (MESURÉE)
- modele_requis (local/fort)

### 2. Tests réels pour chaque outil
- Exécution d'un cas d'usage par outil
- Vérification par code des critères de réussite
- Rapport OK/KO avec preuves

### 3. Branchements terminés
- LlamaParse (si clé dispo) ou marqué "dormant avec action requise"
- Jina Reader (test lecture markdown)
- Jina Rerank (test reclassement)
- Jina Embeddings (test embeddings)
- NewsAPI (test requête actualités)
- Voix Piper (test si installé dans studio)
- Médias de stock (si API dispo)
- Postiz brouillons (test connexion OAuth)

### 3. Matrice de couverture mise à jour
COUVERTURE.md mis à jour avec nouveaux statuts après actions ÉTAPE 2.

## Décomposition par priorité

### Priorité 1 : Outils registry gateway (33 outils)
Tous les 33 outils de TOOL_REGISTRY nécessitent une fiche CHEF_SPEC.md. Les plus critiques :
- web_search → déjà testé dans test_smoke.py
- deep_research → tests existants mais pas schéma CHEF_SPEC.md
- Les 5 outils code (code_list_files, code_read_file, code_write_file, code_run, freellm_status)
- Les 5 outils PDF (pdf_extract_text, doc_parse, pdf_ocr, pdf_replace_text, pdf_merge, pdf_export) - mais pdf_extract_text et pdf_ocr/etc sont dans tools_pdf.py
- taskflow, aider_edit, code_agent, freellm_status, capacity_status, keys_status

### Priorité 2 : Outils PDF (4 outils)
- tool_pdf_ocr → fichier déjà existant, besoin fiche + test
- tool_pdf_replace → besoin fiche + test  
- tool_pdf_merge → besoin fiche + test

### Priorité 3 : Outils vidéo/studio (18 outils)
- video_render → le plus critique, déjà testé partly
- video_montage → besoin test
- tts_generate → besoin test si Piper dispo
- video_models, video_list_assets → need fiche

### Priorité 4 : Outils pc_app (5 outils)
- web_search → tests existants
- deep_research → tests existants
- pdf_extract → tests existants
- taskflow → prompt _PLAN_PROMPT existe, besoin intégration
- osint_tools → partiel

### Priorité 5 : Outils coderr (4 outils)
- Documentation existante mais pas de fiches CHEF_SPEC.md standardisées

### Priorité 6 : Services (11 services)
- LlamaParse, Jina, NewsAPI → dormants (besoin clés)
- Postiz → exposé mais non testé en bout en ligne
- Capacité, Missions, Connecteurs → documentation partielle

## Plan d'action détaillé

### Semaine 1 (Premiers jours)
- [ ] Créer fiches CHEF_SPEC.md pour web_search, deep_research, pdf_ocr, pdf_replace_text, pdf_merge
- [ ] Test réel de chaque outil (1 test par outil)
- [ ] Mettre à jour COUVERTURE.md avec nouveaux statuts

### Semaine 2
- [ ] Créer fiches pour taskflow, code_agent, aider_edit
- [ ] Test réel de chaque outil
- [ ] Début de branchements LlamaParse/Jina (même si dormants, documenter)

### Semaine 3
- [ ] Créer fiches pour outils vidéo restants
- [ ] Test vidéo si studio dispo, sinon marquer avec état
- [ ] Finaliser matrice couverture

### Semaine 4
- [ ] Documenter services dormants (LlamaParse, Jina, NewsAPI, connecteurs)
- [ ] Page "Couverture" dans portail (première version)
- [ ] Rapport honnête avec chiffres bruts

## Mesures de succès attendues

| Indicateur | Avant ÉTAPE 2 | Après ÉTAPE 2 | Objectif final |
|---|---|---|---|
| Outils avec fiche CHEF_SPEC.md | 2 (Director + Intent indirectement) | ≥ 20 | ≥ 50 |
| Outils testés en réel | 0 (hors tests existants partiels) | ≥ 15 | ≥ 30 |
| Services dormants identifiés | 6 | 6 | 6 (avec plan d'action) |
| Couverture globale | 2 OK / 86 ⚠️ | ≥ 20 ✅ / ≤ 50 ⚠️ | ≥ 80 % d'OK |

---

*Fin d'ETAPE2_STATUS.md. Analyse complète des 86 items non exposés + 6 dormants. Priorités définies. Plan d'action sur 4 semaines.*