# -*- coding: utf-8 -*-
"""Registre unique des capacités (source de vérité, directive 13).

Un seul endroit décrit CE QUE le système sait faire, comment l'appeler, ce
qu'il exige, ce qu'il coûte et par quoi le remplacer. Les schémas d'appel
restent ceux du registre d'outils de la gateway (aucune duplication de liste) ;
les capacités HTTP des apps sont ajoutées par `http_caps` avec le même format.

Le registre ne fait PAS de choix : il fournit des faits au planificateur
(`planner.py`) et au chef (`chef.py`).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

# --------------------------------------------------------------------------
# Catégories publiques
# --------------------------------------------------------------------------

CATEGORIES = [
    "documents", "recherche", "images", "audio", "video", "developpement",
    "automatisation", "memoire", "social", "systeme", "connecteurs",
    "planification", "gouvernance", "business", "autre",
]

_CATEGORY_RULES: List[tuple[tuple[str, ...], str]] = [
    (("pdf", "doc", "ocr", "excel", "xlsx", "ppt", "pptx", "word", "docx"), "documents"),
    (("web", "research", "news", "jina", "rerank", "searx", "page", "read_url"), "recherche"),
    (("vision", "image", "stock"), "images"),
    (("transcribe", "tts", "audio", "voice", "speech"), "audio"),
    (("video", "render", "montage", "media", "template", "faceless", "style"), "video"),
    (("code", "patch", "test", "run_cmd", "aider", "git"), "developpement"),
    (("schedule", "cron", "playbook", "workflow", "mission", "task", "batch", "automation"), "automatisation"),
    (("memory", "remember", "recall"), "memoire"),
    (("social", "postiz", "draft", "publish", "connector"), "social"),
    (("system", "service", "status", "model", "app_", "setting", "log", "key", "capacity", "freellm"), "systeme"),
    (("plan", "decision", "approval", "audit", "rigor", "experiment", "metric", "need", "standard", "eco"), "gouvernance"),
]

# Métadonnées fines des outils déjà déclarés. Les entrées absentes reçoivent
# des valeurs déduites du nom + du schéma (jamais une liste à maintenir en
# parallèle du registre).
TOOL_META: Dict[str, Dict[str, Any]] = {
    "book_generate": {"category": "documents", "risk": "write_reversible",
                      "terms": "livre ebook roman manuel chapitres sommaire écrire générer book novel كتابة كتاب Infinite Bookshelf",
                      "limits": "1 à 20 chapitres ; longueur cible, pas de pagination garantie ; aucune publication",
                      "output": "job persistant, titre, chapitres et fichiers Markdown/texte, PDF optionnel"},
    "book_status": {"category": "systeme", "risk": "read",
                    "terms": "état générateur livres Infinite Bookshelf"},
    "book_list": {"category": "documents", "risk": "read",
                  "terms": "lister chercher livres ebook bibliothèque livres produits"},
    "web_search": {"category": "recherche", "limits": "SearXNG local + relais ; pas de clé",
                   "alternatives": ["deep_research", "news_search"], "terms": "actualité web chercher internet source"},
    "deep_research": {"category": "recherche", "limits": "enquête longue (jusqu'à 180 s par défaut)",
                      "alternatives": ["web_search", "taskflow"], "terms": "enquête osint dossier sources recoupées"},
    "news_search": {"category": "recherche", "requires_env": ["NEWSAPI_KEY"],
                    "limits": "NewsAPI gratuit : 100 requêtes/jour", "cost": "quota newsapi",
                    "alternatives": ["web_search"], "terms": "actualité récente presse headlines"},
    "jina_read": {"category": "recherche", "requires_env": ["JINA_API_KEY"], "cost": "quota jina",
                  "alternatives": ["page_extract", "web_search"], "terms": "lire page markdown propre url"},
    "jina_embed": {"category": "recherche", "requires_env": ["JINA_API_KEY"], "cost": "quota jina",
                   "alternatives": ["memory_search"], "terms": "vecteurs embeddings similarité"},
    "rerank_documents": {"category": "recherche", "requires_env": ["JINA_API_KEY"], "cost": "quota jina",
                         "alternatives": ["memory_search"], "terms": "reclasser pertinence documents"},
    "pdf_extract_text": {"category": "documents", "alternatives": ["pdf_ocr", "doc_parse"],
                         "terms": "texte pdf extraire"},
    "pdf_ocr": {"category": "documents", "alternatives": ["pdf_extract_text", "doc_parse"],
                "terms": "scanné ocr arabe image pdf"},
    "pdf_replace_text": {"category": "documents", "risk": "write_reversible",
                         "alternatives": ["pdf_batch_replace"], "terms": "remplacer modifier texte pdf"},
    "pdf_merge": {"category": "documents", "risk": "write_reversible",
                  "alternatives": ["pdf_split_pages"], "terms": "fusionner joindre pdf"},
    "pdf_export": {"category": "documents", "risk": "write_reversible", "terms": "créer exporter pdf markdown"},
    "document_write": {"category": "documents", "risk": "write_reversible",
                       "alternatives": ["document_revise", "pdf_export"],
                       "terms": "rédiger écrire document article texte livrable markdown"},
    "document_revise": {"category": "documents", "risk": "write_reversible",
                        "alternatives": ["document_write", "blog_post"],
                        "terms": "réviser raccourcir corriger nouvelle version livrable"},
    "obstacle_diagnose": {"category": "systeme", "alternatives": ["casebook_search", "services_status"],
                          "terms": "erreur panne échec diagnostiquer réparer obstacle échelle dépannage"},
    "obstacle_record": {"category": "systeme", "risk": "write_reversible",
                        "alternatives": ["obstacle_diagnose", "casebook_search"],
                        "terms": "enregistrer cas incident remède résolu retour expérience"},
    "casebook_search": {"category": "systeme", "alternatives": ["obstacle_diagnose"],
                        "terms": "chercher cas connu symptôme déjà rencontré mémoire incidents"},
    "casebook_stats": {"category": "systeme", "terms": "statistiques casebook incidents résolus"},
    "dyn_tool_create": {"category": "code", "risk": "write_reversible",
                        "alternatives": ["dyn_tool_run", "tool_factory_status"],
                        "terms": "créer outil à la volée script python nouveau adaptateur venv isolé",
                        "limits": "venv séparé + analyse statique ; pas une sandbox noyau"},
    "dyn_tool_run": {"category": "code",
                     "alternatives": ["dyn_tool_list", "code_run"],
                     "terms": "exécuter outil créé à la volée dynamique appeler adaptateur"},
    "dyn_tool_list": {"category": "code", "alternatives": ["tool_factory_status"],
                      "terms": "lister outils créés à la volée dynamiques vérifiés"},
    "dyn_tool_delete": {"category": "code", "risk": "write_reversible",
                        "terms": "supprimer outil créé à la volée dynamique"},
    "openapi_import": {"category": "code", "risk": "write_reversible",
                       "alternatives": ["dyn_tool_run", "http_request"],
                       "terms": "importer api openapi swagger documentation route http intégrer service",
                       "limits": "GET seulement sauf allow_write ; en-têtes via env:VAR"},
    "manual_get": {"category": "systeme", "alternatives": ["manual_write"],
                   "terms": "manuel mode d'emploi documentation outil réparation"},
    "manual_write": {"category": "systeme", "risk": "write_reversible",
                     "terms": "écrire manuel documentation outil shared"},
    "tool_factory_status": {"category": "systeme", "alternatives": ["dyn_tool_list"],
                            "terms": "état fabrique outils venv isolé dynamiques"},
    "skill_list": {"category": "memoire", "alternatives": ["skill_match", "skill_stats"],
                   "terms": "lister compétences apprises bibliothèque skills maturité"},
    "skill_match": {"category": "memoire", "alternatives": ["skill_list", "memory_search"],
                    "terms": "trouver compétence correspond objectif skills bibliothèque"},
    "skill_record": {"category": "memoire", "risk": "write_reversible",
                     "alternatives": ["skill_stats"],
                     "terms": "enregistrer exécution compétence succès échec fiabilité"},
    "skill_stats": {"category": "memoire", "terms": "statistiques compétences bibliothèque skills"},
    "browse_extract": {"category": "recherche",
                       "alternatives": ["browse_links", "jina_read", "web_search"],
                       "terms": ("lire page web extraire contenu html titre tableau formulaire "
                                 "scraper sans navigateur déterministe read page extract"),
                       "limits": "sans JavaScript ; contenu traité comme donnée non fiable"},
    "browse_links": {"category": "recherche", "alternatives": ["browse_extract"],
                     "terms": "liens page web lister href sortants"},
    "browse_tables": {"category": "recherche", "alternatives": ["browse_extract"],
                      "terms": "tableaux html tableau comparer lignes cellules"},
    "browse_open": {"category": "recherche", "risk": "write_reversible",
                    "alternatives": ["browse_extract", "browser_create_session"],
                    "terms": "ouvrir navigateur page dynamique javascript session",
                    "limits": "session isolée par mission ; navigateur en dernier recours"},
    "browse_text": {"category": "recherche", "alternatives": ["browse_extract"],
                    "terms": "texte session navigateur lire sélecteur"},
    "browse_click": {"category": "recherche", "risk": "write_external",
                     "alternatives": ["browse_task"], "terms": "cliquer lien bouton navigateur",
                     "limits": "action qui modifie l'état : jeton d'approbation Harness requis"},
    "browse_fill": {"category": "recherche", "risk": "write_external",
                    "alternatives": ["browse_task"], "terms": "remplir champ formulaire navigateur",
                    "limits": "approbation Harness requise"},
    "browse_press": {"category": "recherche", "risk": "write_external",
                     "terms": "touche clavier entrer tabulation navigateur",
                     "limits": "approbation Harness requise"},
    "browse_screenshot": {"category": "recherche", "alternatives": ["browse_extract"],
                          "terms": "capture écran page navigateur"},
    "browse_close": {"category": "recherche", "terms": "fermer session navigateur libérer"},
    "browse_task": {"category": "recherche", "risk": "write_external",
                    "alternatives": ["browse_extract", "browse_open"],
                    "terms": ("page dynamique dernier recours étapes explicites scénario "
                              "formulaire connexion browser task"),
                    "limits": "12 étapes max fournies par l'appelant ; aucune action déduite du texte"},
    "browse_status": {"category": "systeme", "terms": "état navigateur extraction sessions"},
    "client_loop_status": {"category": "business", "alternatives": ["source_list", "proof_list"],
                           "terms": "boucle client crm sources preuves état automatisation"},
    "client_add": {"category": "business", "risk": "write_reversible",
                   "alternatives": ["client_list", "client_note"],
                   "terms": "contact client crm prospect ajouter fiche"},
    "client_list": {"category": "business", "alternatives": ["client_add"],
                    "terms": "lister clients crm contacts pipeline"},
    "client_note": {"category": "business", "risk": "write_reversible",
                    "terms": "note client appel devis échange crm"},
    "source_add": {"category": "recherche", "risk": "write_reversible",
                   "alternatives": ["source_sync", "source_list"],
                   "terms": "source rss atom flux json csv page veille déclarer",
                   "limits": "lecture publique seulement ; automation_allowed=false obligatoire"},
    "source_sync": {"category": "recherche", "risk": "read",
                    "alternatives": ["source_items"], "terms": "synchroniser lire flux veille articles"},
    "source_list": {"category": "recherche", "terms": "lister sources flux veille état"},
    "source_items": {"category": "recherche", "terms": "éléments ingérés articles veille titres liens"},
    "proof_add": {"category": "business", "risk": "write_reversible",
                  "alternatives": ["proof_list"], "terms": "preuve fichier sha256 empreinte livrable"},
    "proof_list": {"category": "business", "terms": "lister preuves empreintes livrables"},
    "quality_check": {"category": "documents", "alternatives": ["video_verify", "evaluation"],
                      "terms": ("contrôle qualité document vidéo langue longueur répétition "
                                "ffprobe vérifier"),
                      "limits": "déterministe ; aucun jugement de style par LLM"},


    "doc_parse": {"category": "documents", "requires_env": ["LLAMAPARSE_API_KEY"], "cost": "quota llamaparse",
                  "alternatives": ["pdf_extract_text", "pdf_ocr"], "terms": "docx xlsx pptx tableau parser document complexe"},
    "vision_analyze": {"category": "images", "requires_env": ["MOONDREAM_API_KEY"], "cost": "budget moondream",
                       "alternatives": ["pdf_ocr"], "terms": "image photo décrire analyser vision"},
    "transcribe": {"category": "audio", "terms": "transcrire audio vidéo parole"},
    "tts_premium": {"category": "audio", "requires_env": ["ELEVENLABS_API_KEY"], "cost": "budget elevenlabs",
                    "alternatives": ["video_tts"], "terms": "voix premium synthèse vocale"},
    "video_tts": {"category": "audio", "alternatives": ["tts_premium"], "terms": "voix piper narration"},
    "video_render": {"category": "video", "risk": "write_reversible", "terms": "rendre exporter mp4 video"},
    "video_style_apply": {"category": "video", "risk": "write_reversible", "terms": "style direction artistique video"},
    "video_style_change": {"category": "video", "risk": "write_reversible", "terms": "changer style video existante"},
    "video_styles": {"category": "video", "terms": "catalogue styles video"},
    "video_faceless": {"category": "video", "risk": "write_reversible", "terms": "vidéo sans visage script"},
    "video_brief": {"category": "video", "risk": "read",
                    "limits": "plan LLM du studio, aucun rendu",
                    "terms": "brief plan vidéo script scènes titre description hashtags accroche"},
    "video_produce": {"category": "video", "risk": "write_reversible",
                      "limits": "rendu Remotion réel, vérifié ffprobe, publication approuvée seulement",
                      "terms": "produire vidéo pro youtube tiktok short voix sous-titres montage mp4"},
    "video_make": {"category": "video", "risk": "write_reversible",
                   "limits": "macro unique : mode pro (dossier + ffprobe) ou rapide (pipeline), repli signalé",
                   "terms": "faire créer produire vidéo youtube tiktok short pro rapide mp4"},
    "video_recette": {"category": "video", "risk": "write_reversible",
                      "limits": "moteur six recettes, Remotion par scènes, Piper local, MP4 contrôlé et aucune publication",
                      "terms": "recette vidéo tiktok reel citation explicatif documentaire promo produit scènes remotion"},
    "video_cashcow": {"category": "video", "risk": "write_reversible",
                      "limits": "long format en chapitres ≤180 s (script, rendus studio, concat ffprobe), "
                                "reprise par chapitre, aucune publication",
                      "terms": "cashcow long format top 10 classement actualité faits histoire "
                               "documentaire chaîne youtube 10 minutes une heure chapitres vidéo longue"},
    "video_revise": {"category": "video", "risk": "write_reversible",
                     "terms": "retoucher video modifier animation transition projet remotion"},
    "video_verify": {"category": "video", "risk": "read",
                     "terms": "vérifier vidéo ffprobe format durée audio empreinte"},
    "video_frame": {"category": "video", "risk": "write_reversible",
                    "terms": "miniature image aperçu extraire frame png"},
    "code_agent": {"category": "developpement", "risk": "write_reversible",
                   "terms": "coder programme agent code corriger refactor"},
    "aider_edit": {"category": "developpement", "risk": "write_reversible",
                   "terms": "éditer fichiers code diff patch"},
    "code_run": {"category": "developpement", "risk": "write_reversible",
                 "limits": "commandes exécutées dans le workspace partagé", "terms": "exécuter commande shell test"},
    "taskflow": {"category": "automatisation", "terms": "grande tâche décomposer plusieurs étapes"},
    "memory_write": {"category": "memoire", "terms": "mémoriser retenir note"},
    "memory_search": {"category": "memoire", "terms": "se souvenir mémoire rechercher"},
    "social_schedule": {"category": "social", "risk": "write_reversible", "terms": "programmer brouillon réseaux sociaux"},
    "connector_run": {"category": "connecteurs", "risk": "write_reversible", "terms": "connecteur ssh http externe"},
    "keys_status": {"category": "systeme", "terms": "clés api configuration intégrations"},
    "capacity_status": {"category": "systeme", "terms": "quotas budgets restants carburant"},
    # --- HARNESS computer-use : risque réel aligné sur la politique du Harness ---
    "browser_start": {"category": "systeme", "risk": "write_reversible", "terms": "navigateur chromium playwright démarrer"},
    "browser_stop": {"category": "systeme", "risk": "write_reversible", "terms": "navigateur arrêter fermer"},
    "browser_create_session": {"category": "systeme", "risk": "write_reversible", "terms": "session navigateur isolée mission"},
    "browser_close_session": {"category": "systeme", "risk": "write_reversible", "terms": "session navigateur fermer"},
    "browser_list_sessions": {"category": "systeme", "terms": "sessions navigateur état"},
    "browser_navigate": {"category": "systeme", "risk": "write_reversible", "terms": "naviguer page web url"},
    "browser_back": {"category": "systeme", "risk": "write_reversible", "terms": "retour page précédente"},
    "browser_forward": {"category": "systeme", "risk": "write_reversible", "terms": "page suivante historique"},
    "browser_reload": {"category": "systeme", "risk": "write_reversible", "terms": "recharger page"},
    "browser_get_url": {"category": "systeme", "terms": "url titre page"},
    "browser_get_text": {"category": "systeme", "terms": "texte visible page lecture"},
    "browser_get_html": {"category": "systeme", "terms": "html page source"},
    "browser_get_links": {"category": "systeme", "terms": "liens page"},
    "browser_get_forms": {"category": "systeme", "terms": "formulaires champs"},
    "browser_get_interactive": {"category": "systeme", "terms": "éléments interactifs boutons"},
    "browser_screenshot": {"category": "systeme", "risk": "write_reversible", "terms": "capture écran page png"},
    "browser_click": {"category": "systeme", "risk": "write_reversible", "terms": "cliquer élément lien bouton"},
    "browser_type": {"category": "systeme", "risk": "write_reversible", "terms": "saisir texte champ formulaire"},
    "browser_select": {"category": "systeme", "risk": "write_reversible", "terms": "sélectionner option liste"},
    "browser_check": {"category": "systeme", "risk": "write_reversible", "terms": "cocher case"},
    "browser_uncheck": {"category": "systeme", "risk": "write_reversible", "terms": "décocher case"},
    "browser_press_key": {"category": "systeme", "risk": "write_reversible", "terms": "touche clavier entrée"},
    "browser_scroll": {"category": "systeme", "risk": "write_reversible", "terms": "défiler page"},
    "browser_focus": {"category": "systeme", "risk": "write_reversible", "terms": "focus champ"},
    "browser_download": {"category": "systeme", "risk": "write_reversible", "terms": "télécharger fichier"},
    "browser_list_downloads": {"category": "systeme", "terms": "téléchargements liste artefacts"},
    "browser_status": {"category": "systeme", "terms": "état moteur navigateur"},
    "desktop_status": {"category": "systeme", "terms": "état bureau windows écran"},
    "desktop_open_session": {"category": "systeme", "risk": "write_reversible", "terms": "session bureau mission"},
    "desktop_session_status": {"category": "systeme", "terms": "sessions bureau pids"},
    "desktop_close_session": {"category": "systeme", "risk": "write_reversible", "terms": "fermer session bureau applications"},
    "desktop_list_windows": {"category": "systeme", "terms": "fenêtres listes bureau"},
    "desktop_active_window": {"category": "systeme", "terms": "fenêtre active premier plan"},
    "desktop_focus_window": {"category": "systeme", "risk": "write_reversible", "terms": "activer fenêtre focus"},
    "desktop_element_tree": {"category": "systeme", "terms": "arbre ui automation éléments"},
    "desktop_get_element": {"category": "systeme", "terms": "lire élément valeur"},
    "desktop_screenshot": {"category": "systeme", "risk": "write_reversible", "terms": "capture écran bureau png"},
    "desktop_observe": {"category": "systeme", "risk": "write_reversible", "terms": "observer état bureau capture"},
    "desktop_launch": {"category": "systeme", "risk": "write_reversible", "terms": "lancer ouvrir application notepad"},
    "desktop_set_text": {"category": "systeme", "risk": "write_reversible", "terms": "écrire texte champ structuré"},
    "desktop_type": {"category": "systeme", "risk": "write_reversible", "terms": "taper frappe clavier texte"},
    "desktop_press_key": {"category": "systeme", "risk": "write_reversible", "terms": "raccourci touches clavier"},
    "desktop_click_element": {"category": "systeme", "risk": "write_reversible", "terms": "cliquer élément bouton menu"},
    "desktop_click": {"category": "systeme", "risk": "write_reversible", "terms": "clic souris coordonnées"},
    "desktop_double_click": {"category": "systeme", "risk": "write_reversible", "terms": "double clic souris"},
    "desktop_wait_for_window": {"category": "systeme", "terms": "attendre fenêtre apparition"},
    "desktop_close_window": {"category": "systeme", "risk": "write_reversible", "terms": "fermer fenêtre dialogue"},
    "desktop_move_window": {"category": "systeme", "risk": "write_reversible", "terms": "déplacer redimensionner fenêtre"},
    "desktop_list_processes": {"category": "systeme", "terms": "processus mémoire diagnostic"},
    "harness_status": {"category": "systeme", "terms": "état harness moteurs"},
    "harness_verify": {"category": "gouvernance", "terms": "vérifier moteurs preuves"},
    "harness_recover": {"category": "gouvernance", "risk": "write_reversible", "terms": "récupération sessions orphelines"},
    "harness_events": {"category": "gouvernance", "terms": "journal événements preuves"},
    "harness_approve": {"category": "gouvernance", "terms": "approbation humaine jeton action sensible"},
    "harness_remember": {"category": "memoire", "risk": "write_reversible", "terms": "mémoriser fait durable"},
    "harness_recall": {"category": "memoire", "terms": "rechercher mémoire"},
    "system_status": {"category": "systeme", "terms": "état moteur système quotas workspace"},
    "system_workspace": {"category": "systeme", "terms": "workspace isolé mission fichiers"},
    "system_write_file": {"category": "systeme", "risk": "write_reversible", "terms": "écrire fichier workspace isolé"},
    "system_read_file": {"category": "systeme", "terms": "lire fichier workspace isolé"},
    "system_list_files": {"category": "systeme", "terms": "lister fichiers workspace isolé"},
    "system_run": {"category": "systeme", "risk": "irreversible", "terms": "exécuter commande locale shell processus"},
    "system_runs": {"category": "systeme", "terms": "historique exécutions mission"},
    "system_kill": {"category": "systeme", "risk": "irreversible", "terms": "arrêter processus mission"},
    # --- BOUCLE REVENU : mandat, opportunités, propositions, encaissements ---
    "revenue_status": {"category": "business", "risk": "read",
                       "terms": "argent revenu gagner freelance mandat pipeline encaissement bilan business"},
    "venture_create": {"category": "business", "risk": "write_reversible",
                       "terms": "mandat objectif revenu argent business niche budget échéance"},
    "profile_set": {"category": "business", "risk": "write_reversible",
                    "terms": "profil compétences portfolio tarif cv prestataire"},
    "profile_get": {"category": "business", "risk": "read",
                    "terms": "profil compétences portfolio tarif manquant"},
    "opportunity_scan": {"category": "business", "risk": "read",
                         "limits": "page publique ou session connectée ; Playwright local",
                         "terms": "chercher missions opportunités freelance appels d'offres prospects scanner annonces"},
    "opportunity_add": {"category": "business", "risk": "write_reversible",
                        "terms": "ajouter mission opportunité client besoin devis budget"},
    "opportunity_list": {"category": "business", "risk": "read",
                         "terms": "lister missions opportunités score risque pipeline"},
    "opportunity_update": {"category": "business", "risk": "write_reversible",
                           "terms": "qualifier envoyer répondre gagner perdre statut opportunité"},
    "proposal_draft": {"category": "business", "risk": "write_reversible",
                       "terms": "proposition candidature devis lettre motivation freelance client"},
    "proposal_list": {"category": "business", "risk": "read",
                      "terms": "propositions devis rédigés lister"},
    "proposal_mark_sent": {"category": "business", "risk": "write_reversible",
                           "terms": "proposition envoyée suivi relance"},
    "revenue_record": {"category": "business", "risk": "write_reversible",
                       "terms": "encaisser revenu paiement facture gagné argent reçu",
                       "limits": "référence de preuve, devise et date obligatoires ; statut declared"},
    "revenue_confirm": {"category": "business", "risk": "write_reversible",
                        "terms": "confirmer encaissement déclaré vérifié",
                        "limits": "acte humain séparé de l'enregistrement"},
    "revenue_report": {"category": "business", "risk": "read",
                       "terms": "chiffre d'affaires revenu rapport encaissements métriques"},
    "venture_review": {"category": "business", "risk": "read",
                       "terms": "revue hebdomadaire décision pivot arrêt rentabilité"},
    # --- BLOG : publication réelle WordPress / Ghost / webhook ---
    "blog_status": {"category": "business", "risk": "read",
                    "requires_env": ["BLOG_BASE_URL", "BLOG_USER", "BLOG_APP_PASSWORD"],
                    "limits": "WordPress REST, Ghost Admin API ou webhook signé",
                    "terms": "blog wordpress ghost site article configuration"},
    "blog_post": {"category": "business", "risk": "write_reversible",
                  "terms": "publier article blog rédiger contenu wordpress ghost brouillon"},
    "blog_posts": {"category": "business", "risk": "read",
                   "terms": "articles blog liste publications"},
    # --- AUDIT : valeur réelle mesurée + hygiène prod/proof ---
    "module_audit": {"category": "gouvernance", "risk": "read",
                     "terms": "audit modules utilisés inutilisés expérimental valeur appels réels"},
    "env_status": {"category": "gouvernance", "risk": "read",
                   "terms": "environnement prod proof données preuve hygiène comptage"},
    "proof_purge": {"category": "gouvernance", "risk": "write_destructive",
                    "limits": "sauvegarde SQLite obligatoire avant suppression ; jamais les données prod",
                    "terms": "purger supprimer données preuve proof nettoyage archive"},
    # --- OPS (bloc 1) : superviseur, services non bloquants, chemins sûrs ---
    "supervisor_status": {"category": "gouvernance", "risk": "read",
                          "terms": "superviseur incidents relance automatique état services"},
    "services_status": {"category": "gouvernance", "risk": "read",
                        "terms": "services sains état ports âge mesure non bloquant"},
    "paths_check": {"category": "gouvernance", "risk": "read",
                    "terms": "chemins sûrs racine évasion vérification"},
    "bench_run": {"category": "gouvernance", "risk": "read",
                  "limits": "scénarios réels : peut durer plusieurs minutes et consommer des appels LLM",
                  "terms": "banc scénarios mesures avant après test régression"},
}

_SIDE_EFFECT_RE = re.compile(
    r"(write|save|create|delete|remove|replace|merge|split|rotate|annotate|protect|"
    r"optimize|upload|publish|schedule|send|run|start|stop|load|apply|patch|fill|"
    r"render|generate|record|update|cancel|close|import|init|set|concatenate|trim|extract)",
    re.I)


def infer_category(name: str, description: str = "") -> str:
    blob = f"{name} {description}".lower()
    for keys, cat in _CATEGORY_RULES:
        if any(k in blob for k in keys):
            return cat
    return "autre"


def infer_risk(name: str, description: str = "") -> str:
    if re.search(r"(delete|remove|stop|publish|send|encrypt|decrypt|sanitize)", name, re.I):
        return "irreversible"
    if _SIDE_EFFECT_RE.search(name):
        return "write_reversible"
    return "read"


def _clean(value: Any, limit: int = 600) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


@dataclass
class Capability:
    id: str
    description: str
    category: str = "autre"
    group: str = "gateway"
    kind: str = "tool"                       # tool | http | connector
    schema: Dict[str, Any] = field(default_factory=dict)
    risk: str = "read"
    requires_env: List[str] = field(default_factory=list)
    limits: str = ""
    cost: str = ""
    alternatives: List[str] = field(default_factory=list)
    terms: str = ""
    provider: str = ""
    method: str = ""
    path: str = ""
    handler: str = ""
    output: str = ""
    added_at: float = field(default_factory=time.time)

    @property
    def configured(self) -> bool:
        """Les variables exigées sont-elles présentes (valeur non vide) ?"""
        for env in self.requires_env:
            if not str(os.environ.get(env) or "").strip():
                return False
        return True

    def public(self, available: Optional[bool] = None) -> Dict[str, Any]:
        schema = self.schema or {}
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        return {
            "id": self.id,
            "description": self.description,
            "category": self.category,
            "group": self.group,
            "kind": self.kind,
            "risk": self.risk,
            "provider": self.provider,
            "method": self.method,
            "path": self.path,
            "inputs": [
                {"name": k, "type": (v or {}).get("type", "any"),
                 "required": k in required,
                 "description": _clean((v or {}).get("description", ""), 240),
                 "enum": (v or {}).get("enum")}
                for k, v in props.items()
            ],
            "output": self.output or "texte ou JSON du service appelé",
            "requires_env": self.requires_env,
            "configured": self.configured,
            "available": bool(self.configured) if available is None else bool(available),
            "limits": self.limits,
            "cost": self.cost,
            "alternatives": self.alternatives,
            "selection_terms": self.terms,
            "error_handling": "erreur explicite renvoyée au chef ; jamais de valeur simulée",
        }


class CapabilityRegistry:
    def __init__(self) -> None:
        self._items: Dict[str, Capability] = {}
        self._health: Dict[str, str] = {}

    # ------------------------------------------------------------- écriture
    def register(self, cap: Capability) -> Capability:
        cap.id = str(cap.id or "").strip()
        if not cap.id:
            raise ValueError("capacité sans identifiant")
        if cap.id in self._items:
            # Mise à jour additive : les faits nouveaux écrasent, jamais la liste.
            old = self._items[cap.id]
            cap.added_at = old.added_at
        self._items[cap.id] = cap
        return cap

    def register_tool(self, name: str, schema: Dict[str, Any], group: str,
                      description: str = "", **overrides: Any) -> Capability:
        meta = dict(TOOL_META.get(name) or {})
        meta.update(overrides)
        desc = _clean(description or (schema.get("description") if schema else "") or name)
        cap = Capability(
            id=name,
            description=desc,
            category=meta.get("category") or infer_category(name, desc),
            group=group,
            kind="tool",
            schema=schema or {"type": "object", "properties": {}},
            risk=meta.get("risk") or infer_risk(name, desc),
            requires_env=list(meta.get("requires_env") or []),
            limits=_clean(meta.get("limits", "")),
            cost=_clean(meta.get("cost", "")),
            alternatives=list(meta.get("alternatives") or []),
            terms=_clean(meta.get("terms", "")),
            output=_clean(meta.get("output", "")),
        )
        return self.register(cap)

    def register_http(self, cap: Capability) -> Capability:
        cap.kind = "http"
        return self.register(cap)

    def ingest_tools(self, tool_registry: Dict[str, List[dict]],
                     group_labels: Optional[Dict[str, str]] = None) -> int:
        """Absorbe le registre d'outils existant (une seule liste, pas deux)."""
        n = 0
        labels = group_labels or {}
        for group, tools in (tool_registry or {}).items():
            label = labels.get(group, group)
            for item in tools or []:
                fn = item.get("function") if isinstance(item, dict) else None
                if not isinstance(fn, dict) or not fn.get("name"):
                    continue
                name = str(fn["name"])
                if name in self._items and self._items[name].kind == "http":
                    continue
                self.register_tool(name, fn.get("parameters") or {}, label,
                                   str(fn.get("description") or ""))
                n += 1
        return n

    # -------------------------------------------------------------- lecture
    def get(self, cap_id: str) -> Optional[Capability]:
        return self._items.get(str(cap_id))

    def all(self) -> List[Capability]:
        return list(self._items.values())

    def by_category(self, category: str) -> List[Capability]:
        return [c for c in self._items.values() if c.category == category]

    def ids(self) -> List[str]:
        return sorted(self._items)

    def stats(self) -> Dict[str, Any]:
        cats: Dict[str, int] = {}
        kinds: Dict[str, int] = {}
        for cap in self._items.values():
            cats[cap.category] = cats.get(cap.category, 0) + 1
            kinds[cap.kind] = kinds.get(cap.kind, 0) + 1
        configured = sum(1 for c in self._items.values() if c.configured)
        return {"total": len(self._items), "by_category": cats, "by_kind": kinds,
                "configured": configured,
                "unconfigured": len(self._items) - configured,
                "categories": CATEGORIES}

    def set_health(self, health: Dict[str, str]) -> None:
        self._health = {str(k): str(v) for k, v in (health or {}).items()}

    def health(self, provider: str) -> str:
        return self._health.get(provider, "unknown")

    def providers(self) -> Dict[str, str]:
        return dict(self._health)

    def public_all(self) -> List[Dict[str, Any]]:
        out = []
        for cap in sorted(self._items.values(), key=lambda c: (c.category, c.id)):
            available = cap.configured
            if cap.provider and self._health.get(cap.provider) == "down":
                available = False
            out.append(cap.public(available=available))
        return out

    def search(self, query: str, limit: int = 12) -> List[Capability]:
        """Recherche lexicale simple (le planificateur fait le vrai scoring)."""
        from gateway.agent.planner import score_capability
        text = str(query or "")
        scored = [(score_capability(text, c)["score"], c) for c in self._items.values()]
        scored.sort(key=lambda t: -t[0])
        return [c for s, c in scored[:max(1, limit)] if s > 0]


REGISTRY = CapabilityRegistry()


def register_connector_capabilities(connector_names: Iterable[str]) -> None:
    for name in connector_names or []:
        REGISTRY.register(Capability(
            id=f"connector:{name}", description=f"Connecteur déclaré '{name}' (action requise)",
            category="connecteurs", group="connecteurs", kind="connector",
            risk="write_reversible", terms="connecteur externe ssh http",
            limits="liste blanche + sauvegarde + approbations appliquées par le code",
            schema={"type": "object", "required": ["action"],
                    "properties": {
                        "action": {"type": "string",
                                   "description": "Action/route/commande autorisée par le connecteur"},
                        "params": {"type": "object", "description": "Paramètres de l'action"},
                        "dry_run": {"type": "boolean",
                                    "description": "true = décrit l'appel sans l'exécuter"},
                    }, "additionalProperties": False},
        ))
