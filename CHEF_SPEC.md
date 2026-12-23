# CHEF_SPEC.md — Contrats et schémas pour l'agent chef d'orchestre
## (ÉTAPE 1 : spécifications seulement, pas de code modifié)

## 1. Entrée de catalogue (une par tâche)

Chaque tâche du catalogue porte ces champs. Tous les schémas sont en JSON
Schema (format JSON pour la validation par code, pas par prompt).

### 1.1 Schéma d'entrée de tâche

```json
{
  "type": "object",
  "properties": {
    "id": {
      "type": "string",
      "description": "Identifiant unique dans le catalogue (ex: 'video_v_montage', 'code_python', 'pdf_ocr')"
    },
    "titre": {
      "type": "string",
      "description": "Titre court de la tâche (FR)"
    },
    "titre_en": {
      "type": "string",
      "description": "Titre court de la tâche (EN)"
    },
    "titre_ar": {
      "type": "string",
      "description": "Titre court de la tâche (AR)"
    },
    "quand_l_utiliser": {
      "type": "string",
      "description": "Description en français de quand utiliser cette tâche"
    },
    "quand_l_utiliser_en": {
      "type": "string",
      "description": "English description of when to use this task"
    },
    "ne_pas_utiliser_si": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Liste de conditions d'utilisation à éviter"
    },
    "exemples_de_demandes": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Exemples de demandes utilisateurs (FR/EN/AR)"
    },
    "entrees": {
      "type": "object",
      "properties": {
        "sujet": {"type": "string", "description": "Sujet libre de la tâche"},
        "langue": {"type": "string", "description": "FR/EN/AR", "enum": ["FR", "EN", "AR"]},
        "contexte": {"type": "string", "description": "Contexte optionnel"},
        "fichier_entree": {"type": "string", "description": "Chemin fichier d'entrée le cas échéant"}
      },
      "required": ["sujet"],
      "additionalProperties": false
    },
    "sorties": {
      "type": "object",
      "description": "Schéma de la sortie + fichiers produits",
      "oneOf": [
        {
          "description": "Sortie texte",
          "properties": {
            "type": {"type": "string", "enum": ["texte"]},
            "contenu": {"type": "string", "description": "Contenu texte généré"},
            "fichier": {"type": "string", "format": "path", "description": "Chemin fichier optionnel"}
          },
          "required": ["type", "contenu"]
        },
        {
          "description": "Sortie code",
          "properties": {
            "type": {"type": "string", "enum": ["code"]},
            "langage": {"type": "string", "description": "Python, JavaScript, etc."},
            "contenu": {"type": "string", "description": "Code généré"},
            "fichier": {"type": "string", "format": "path", "description": "Chemin fichier .py .js etc."}
          },
          "required": ["type", "langage", "contenu"]
        },
        {
          "description": "Sortie vidéo",
          "properties": {
            "type": {"type": "string", "enum": ["video_v", "video_h"]},
            "style": {"type": "string", "description": "rapport largeur:hauteur, ex: 9:16 ou 16:9"},
            "contenu": {"type": "string", "description": "Slogan ou sujet vidéo"},
            "fichier": {"type": "string", "format": "path", "description": "Chemin fichier MP4"}
          },
          "required": ["type", "contenu", "style"]
        },
        {
          "description": "Sortie PDF",
          "properties": {
            "type": {"type": "string", "enum": ["pdf_ocr", "pdf_replace", "pdf_merge"]},
            "fichier_sortie": {"type": "string", "format": "path", "description": "Chemin PDF produit"}
          },
          "required": ["type", "fichier_sortie"]
        },
        {
          "description": "Sortie recherche",
          "properties": {
            "type": {"type": "string", "enum": ["recherche"]},
            "resultats": {"type": "array", "items": {"type": "object"}, "description": "Extraits trouvés"},
            "sources": {"type": "array", "items": {"type": "string"}, "description": "URLs ou chemins sources"}
          },
          "required": ["type", "resultats", "sources"]
        }
      ]
    },
    "agent": {
      "type": "string",
      "description": "Agent spécialiste attribué (ex: 'code_specialist', 'video_specialist', 'research_specialist')"
    },
    "outils_autorises": {
      "type": "array",
      "items": {"type": "string"},
      "minItems": 1,
      "maxItems": 5,
      "description": "Outils autorisés pour cet agent (liste fermée par code)"
    },
    "prerequis": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Prérequis (fichiers, modèles, services démarrés)"
    },
    "criteres_de_reussite": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Vérifications exécutables par code (voir §2 fiche agent)"
    },
    "risque": {
      "type": "string",
      "enum": ["lecture", "écriture_réversible", "écriture_irréversible", "argent"],
      "description": "Niveau de risque : lecture de fichiers, écriture réversible (nouveau fichier), écriture irréversible (modification en place), argent"
    },
    "duree_typique_s": {
      "type": "integer",
      "description": "Durée typique en secondes (MESURÉE dans le système réel)"
    },
    "modele_requis": {
      "type": "string",
      "enum": ["local", "fort"],
      "description": "Modèle requis : 'local' = modèle locale chargé, 'fort' = modèle cloud puissant"
    }
  },
  "required": ["id", "titre", "entrees", "sorties", "agent", "outils_autorises",
               "prerequis", "criteres_de_reussite", "risque", "duree_typique_s", "modele_requis"],
  "additionalProperties": false
}
```

### 1.2 Exemples d'entrées de catalogue (tiré du CODE REAL)

#### Tâche : Vidéo verticale
```json
{
  "id": "video_v_montage",
  "titre": "Montage vidéo vertical",
  "titre_en": "Vertical video montage",
  "titre_ar": "مونتاج فيديو عمودي",
  "quand_l_utiliser": "Quand l'utilisateur demande une vidéo pour mobile, Stories, TikTok, Reels",
  "quand_l_utiliser_en": "When user asks for mobile video, Stories, TikTok, Reels",
  "ne_pas_utiliser_si": ["Demande vidéo longue durée > 30 min"],
  "exemples_de_demandes": [
    "Fais une vidéo sur l'IA pour TikTok",
    "Create a vertical video about artificial intelligence",
    "اجعل فيديو قصيرا عن الذكاء الاصطناعي لـ TikTok"
  ],
  "entrees": {
    "sujet": "Chaîne de caractères décrivant le sujet de la vidéo",
    "langue": "FR",
    "contexte": "Optionnel : contexte additionnel"
  },
  "sorties": {
    "type": "video_v",
    "style": "9:16",
    "contenu": "Sujet de la vidéo",
    "fichier": "Chemin vers fichier MP4 1080p vertical"
  },
  "agent": "video_specialist",
  "outils_autorises": ["monter_video", "exporter_video", "tts_generator"],
  "prerequis": ["service_video_disponible", "modele_tts_disponible"],
  "critères_de_reussite": [
    "Fichier MP4 existant et non vide",
    "ffprobe confirme résolution 720x1280 ou 1080x1920",
    "Durée ≤ durée_max_specifiée"
  ],
  "risque": "écriture_réversible",
  "duree_typique_s": 15,
  "modele_requis": "local"
}
```

#### Tâche : Code Python
```json
{
  "id": "code_python",
  "titre": "Génération code Python",
  "titre_en": "Python code generation",
  "titre_ar": "إنشاء كود بايثون",
  "quand_l_utiliser": "Quand l'utilisateur demande d'écrire ou de compléter du code Python",
  "exemples_de_demandes": [
    "Écrit une fonction Python pour trier",
    "Write a Python function to sort",
    "اكتب دالة بايثون للترتيب"
  ],
  "entrees": {
    "sujet": "Description de ce que le code doit faire",
    "langage": "python"
  },
  "sorties": {
    "type": "code",
    "langage": "python",
    "contenu": "Code Python complet commenté",
    "fichier": "Chemin vers fichier .py"
  },
  "agent": "code_specialist",
  "outils_autorises": ["code_generator", "executer_locally"],
  "prerequis": ["modèle_code_disponible"],
  "critères_de_reussite": [
    "Fichier .py existant et non vide",
    "Le code est syntaxiquement valide (vérification par compilation Python)",
    "Des tests unitaires sont inclus et passent"
  ],
  "risque": "lecture",
  "duree_typique_s": 5,
  "modele_requis": "local"
}
```

#### Tâche : PDF OCR
```json
{
  "id": "pdf_ocr",
  "titre": "OCR sur PDF",
  "titre_en": "PDF OCR",
  "titre_ar": "OCR PDF",
  "quand_l_utiliser": "Quand un PDF scanné doit être lu comme texte",
  "exemples_de_demandes": [
    "Fais OCR sur ce PDF",
    "Do OCR on this PDF",
    "جر OCR على هذا pdf"
  ],
  "entrees": {
    "langue": "ar",
    "fichier_entree": "Chemin vers fichier PDF scanné"
  },
  "sorties": {
    "type": "pdf_ocr",
    "fichier_sortie": "Chemin vers PDF OCRisé + texte extrait"
  },
  "agent": "pdf_specialist",
  "outils_autorises": ["tool_pdf_ocr"],
  "prerequis": ["service_pdfsurgeon_en_cours"],
  "critères_de_reussite": [
    "Fichier PDF de sortie existant et non vide",
    "Texte extrait commence par un mot reconnaissable",
    "Confiance OCR > 0.3"
  ],
  "risque": "écriture_réversible",
  "duree_typique_s": 8,
  "modele_requis": "local"
}
```

## 2. Fiche d'agent spécialiste

Chaque agent spécialiste dispose de ces informations, codifiées par code, pas par prompt.

### 2.1 Schéma de fiche d'agent spécialiste

```json
{
  "type": "object",
  "properties": {
    "mission": {
      "type": "string",
      "description": "Mission en une phrase"
    },
    "sait_faire": {
      "type": "string",
      "description": "Ce que l'agent sait faire concrètement"
    },
    "ne_sait_pas_faire": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Ce que l'agent ne sait pas faire (bornes strictes)"
    },
    "procedure": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Étapes précises du « comment » (une étape = une ligne)"
    },
    "checklist_qualite": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Lignes de vérification qualité (cochée manuellement ou par code)"
    },
    "contexte_recu": {
      "type": "string",
      "description": "Description du brief de tâche + artefacts d'entrée UNIQUEMENT (pas conversation entière)"
    },
    "limites": {
      "type": "object",
      "properties": {
        "étapes_maximales": {"type": "integer", "description": "Nombre max d'étapes consécutives"},
        "duree_maximale_s": {"type": "integer", "description": "Durée max en secondes"},
        "appels_outils_max": {"type": "integer", "description": "Max d'appels d'outil par tâche"}
      },
      "required": ["étapes_maximales", "duree_maximale_s", "appels_outils_max"]
    },
    "format_rapport": {
      "type": "object",
      "properties": {
        "statut": {"type": "string", "enum": ["ok", "echec", "partiel"]},
        "livrables": {
          "type": "array",
          "items": {"type": "string"},
          "description": "Noms de fichiers produits"
        },
        "mesures": {
          "type": "object",
          "properties": {
            "duree_reelle_s": {"type": "integer"},
            "taille_fichier_octets": {"type": "integer"}
          },
          "required": ["duree_reelle_s"]
        },
        "avis": {
          "type": "object",
          "properties": {
            "confiance": {"type": "number", "minimum": 0, "maximum": 1, "description": "Note de confiance 0-1"},
            "risques": {
              "type": "array",
              "items": {"type": "string"},
              "description": "Risques identifiés par l'agent"
            },
            "suggestions": {
              "type": "array",
              "items": {"type": "string"},
              "description": "Suggestions de l'agent pour amélioration"
            }
          },
          "required": ["confiance", "risques", "suggestions"]
        }
      },
      "required": ["statut", "livrables", "mesures", "avis"]
    }
  },
  "required": ["mission", "sait_faire", "ne_sait_pas_faire", "procedure",
               "checklist_qualite", "contexte_recu", "limites", "format_rapport"],
  "additionalProperties": false
}
```

### 2.2 Exemples de fiches d'agents

#### Fiche : video_specialist
```json
{
  "mission": "Monter et exporter une vidéo selon style et sujet donnés",
  "sait_faire": "Utiliser monter_video (style 9:16 ou 16:9) puis exporter_video (MP4 1080p)",
  "ne_sait_pas_faire": ["Générer de la voix off sans outil TTS", "Réaliser un montage créatif complexe"],
  "procedure": [
    "Recevoir brief sujet + style (9:16 ou 16:9)",
    "Appeler monter_video avec style approprié",
    "Appeler exporter_video format MP4 résolution 1080p",
    "Vérifier fichier de sortie avec ffprobe",
    "Rapporter chemin fichier + mesures"
  ],
  "checklist_qualite": [
    "Style vidéo correct (9:16 ou 16:9)",
    "Fichier de sortie non corrompu",
    "Durée dans les limites demandées"
  ],
  "contexte_recu": "Brief de tâche : sujet 'IA pour TikTok', style video_v. Artifices : Aucun (sujet texte seul).",
  "limites": {
    "étapes_maximales": 3,
    "duree_maximale_s": 60,
    "appels_outils_max": 5
  },
  "format_rapport": {
    "statut": "ok",
    "livrables": ["video_ia_9_16.mp4"],
    "mesures": {"duree_reelle_s": 15, "taille_fichier_octets": 2100000},
    "avis": {
      "confiance": 0.95,
      "risques": ["Modèle TTS non disponible -> voix par défaut"],
      "suggestions": ["Utiliser voix locale si disponible"]
    }
  }
}
```

#### Fiche : code_specialist
```json
{
  "mission": "Générer et valider du code Python commenté avec tests",
  "sait_faire": "Utiliser code_generator + executer_locally pour tester",
  "ne_sait_pas_faire": ["Débogage complexe d'exécution en erreur", "Optimisation algorithmique"],
  "procedure": [
    "Recevoir description sujet code",
    "Appeler code_generator langage python + commenter + tester",
    "Appeler executer_locally avec code généré",
    "Vérifier résultats d'exécution",
    "Rapporter code + résultats tests + fichier .py"
  ],
  "checklist_qualite": [
    "Code syntaxiquement valide",
    "Tests inclus et au moins un passe",
    "Commentaires explicatifs présents"
  ],
  "contexte_recu": "Brief : 'Écrit une fonction Python pour trier'. Artifices : aucun.",
  "limites": {
    "étapes_maximales": 4,
    "duree_maximale_s": 30,
    "appels_outils_max": 5
  },
  "format_rapport": {
    "statut": "ok",
    "livrables": ["code_sortie.py"],
    "mesures": {"duree_reelle_s": 8, "taille_fichier_octets": 45000},
    "avis": {
      "confiance": 0.98,
      "risques": [],
      "suggestions": []
    }
  }
}
```

## 3. Brief d'intention

### 3.1 Schéma de brief d'intention

```json
{
  "type": "object",
  "properties": {
    "objectif": {
      "type": "string",
      "description": "Objectif principal en une phrase"
    },
    "livrables": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Fichiers ou résultats attendus"
    },
    "contraintes": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Contraintes techniques ou business"
    },
    "langue": {
      "type": "string",
      "enum": ["FR", "EN", "AR"],
      "description": "Langue de la réponse"
    },
    "format": {
      "type": "string",
      "enum": ["texte", "code", "video_v", "video_h", "pdf", "recherche", "voix"],
      "description": "Format de sortie attendu"
    },
    "public": {
      "type": "string",
      "enum": ["interne", "client", "public"],
      "description": "Public visé"
    },
    "niveau_qualite": {
      "type": "string",
      "enum": ["standard", "haut", "exigeant"],
      "description": "Niveau de qualité attendu"
    },
    "delai_max_s": {
      "type": "integer",
      "description": "Délai maximum en secondes"
    },
    "confiance": {
      "type": "number",
      "minimum": 0,
      "maximum": 1,
      "description": "Confiance du chef dans cet brief (propre champ, pas d'inférence présentée comme fait)"
    },
    "hypothèses": {
      "type": "array",
      "items": {"type": "string"},
      "description": "Hypothèses explicites du chef sur la demande"
    }
  },
  "required": ["objectif", "livrables", "contraintes", "langue", "format", "public",
               "niveau_qualite", "delai_max_s", "confiance", "hypothèses"],
  "additionalProperties": false
}
```

### 3.2 Exemple de brief

```json
{
  "objectif": "Générer une vidéo verticale sur l'intelligence artificielle pour partager sur les réseaux sociaux",
  "livrables": ["video_ia_verticale.mp4"],
  "contraintes": ["Durée ≤ 15 secondes", "Style 9:16", "Format MP4"],
  "langue": "FR",
  "format": "video_v",
  "public": "public",
  "niveau_qualite": "standard",
  "delai_max_s": 30,
  "confiance": 0.9,
  "hypothèses": [
    "L'utilisateur veut une vidéo courte pour TikTok/Reels",
    "La synthèse vocale par défaut convient",
    "Le sujet 'IA' peut être traité en 15 secondes"
  ]
}
```

## 4. Verdict du chef (liste fermée)

Le chef rend un verdict parmi cette liste fermée. Aucune autre valeur n'est acceptée par le code.

```json
{
  "type": "string",
  "enum": ["accepter", "corriger", "réassigner", "escalader_modele", "demander_utilisateur", "abandonner"]
```

### 4.1 Description des verdicts

| Verdict | Quand appliquer | Action |
|---|---|---|
| `accepter` | Tous les critères_de_reussite sont remplis, rapport du spécialiste valide | Tâche terminée, livrables acceptés |
| `corriger` | Rapport partiel ou mineures corrections nécessaires | Retour au spécialiste avec retour précis (max 2 fois par tâche) |
| `réassigner` | L'agent spécialiste n'est pas le bon pour la tâche | Confier à un autre agent du catalogue |
| `escalader_modele` | Le modèle local n'est pas assez performant | Basculer vers un modèle cloud plus fort (après validation échec vérifié) |
| `demander_utilisateur` | Ambiguïté qui change fortement le résultat, coût ou action irréversible | Poser une question claire à l'utilisateur (max 2 questions par run) |
| `abandonner` | Échec irrevable après 2 corrections + réassignations | Signaler à l'utilisateur avec explication |

### 4.2 Schéma de retour de verdict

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
    }
  },
  "required": ["verdict", "raison_courte"],
  "additionalProperties": false
}
```

---

*Fin du CHEF_SPEC.md. Toutes les entrées sont des schémas JSON de validation par code, avec exemples tirés du code réel analysé. Aucun code n'a été modifié à cette étape.*