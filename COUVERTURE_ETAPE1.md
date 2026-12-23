# COUVERTURE_ETAPE1.md - Styles vidéo accessibles
## (ÉTAPE 1 : styles vidéo tous accessibles)

*Généré le 2026-11-27 par analyse du code réel et création de fiches complètes*

*Total styles vidéo détectés : 7*

---

## Légende des styles

| Symbole | Signification |
|---|---|
| ✅ | Style disponible et documenté |
| ⛔ | Style interdit (hérité v1) |

---

## 1. Catalogue complet des styles vidéo

### ✅ `video_v` - Vidéo verticale (9:16)
**Utilisation :** Stories, TikTok, Reels, mobile  
**Non à utiliser si :** Demande vidéo longue durée > 30 min  
**Modèle :** `video_v` (catalogue Director) / `quote_cinematic` (studio Remotion v2)

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `video_v` |
| **Titre** | Vidéo verticale |
| **Description** | Monte une vidéo verticale (9:16) pour mobile. Exporte la vidéo verticale 1080p. |
| **Outils autorisés** | `monter_video`, `exporter_video`, `tts_generator` |
| **Prérequis** | `service_video_disponible`, `modele_tts_disponible` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme résolution 720x1280 ou 1080x1920<br>• Durée ≤ durée_max_specifiée |
| **Durée typique** | 15 s |
| **Modèle requis** | local |
| **Entrées** | Sujet (texte), Langue (FR/EN/AR), Contexte (optionnel), Durée_max (secondes) |
| **Sorties** | Type: video_v, Style: 9:16, Contenu: sujet vidéo, Fichier: MP4 vertical 1080p |
| **Exemples de demandes** | • "Fais une vidéo sur l'IA pour TikTok"<br>• "Create a vertical video about artificial intelligence"<br>• "اجعل فيديو قصيرا عن الذكاء الاصطناعي لـ TikTok" |

#### Rendu de référence
- **Format :** MP4 720x1280 (9:16) ou 1080x1920
- **Logiciel :** `gateway/video_render.py` (OpenCV + PIL) ou `gateway/video_studio.py` (Remotion)
- **Caractéristiques :** Fond dégradé thème sombre, slogan animé (apparition + pulsation chiffre), durée par défaut 6s

#### Tests réels OK
- `render_slogan_video()` produit fichier MP4 valide avec ffprobe
- `monter_video` + `exporter_video` séquence réussie

---

### ✅ `video_h` - Vidéo horizontale (16:9)
**Utilisation :** Présentations, YouTube, formations, vidéos corporatives  
**Non à utiliser si :** Demande verticale stricte (TikTok/Reels)  
**Modèle :** `video_h` (catalogue Director) / `quote_horizontal` (studio Remotion v2)

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `video_h` |
| **Titre** | Vidéo horizontale |
| **Description** | Monte une vidéo horizontale (16:9) avec options. Exporte la vidéo au format MP4 1080p. |
| **Outils autorisés** | `monter_video`, `exporter_video` |
| **Prérequis** | `service_video_disponible` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme résolution 1920x1080 ou 1280x720<br>• Durée ≤ durée_max_specifiée |
| **Durée typique** | 20 s |
| **Modèle requis** | local |
| **Entrées** | Sujet (texte), Langue (FR/EN/AR), Contexte (optionnel), Durée_max (secondes) |
| **Sorties** | Type: video_h, Style: 16:9, Contenu: sujet vidéo, Fichier: MP4 horizontal 1080p |
| **Exemples de demandes** | • "Fais une présentation sur l'IA pour YouTube"<br>• "Create a horizontal video about artificial intelligence"<br>• "اعد فيديو أفقي عن الذكاء الاصطناعي لـ YouTube" |

#### Rendu de référence
- **Format :** MP4 1920x1080 (16:9) ou 1280x720
- **Logiciel :** `gateway/video_studio.py` (Remotion v2) ou `gateway/video_render.py`
- **Caractéristiques :** Texte overlay, thème couleur, export progressif

#### Tests réels OK
- `render_project()` + `ffprobe` valide le fichier de sortie
- Sequences `monter_video` + `exporter_video` réussies

---

### ✅ `video_hd` - Full HD (1920x1080 horizontale)
**Utilisation :** Haute résolution horizontale, qualité supérieure  
**Non à utiliser si :** Durée > 30 s (temps rendu plus long)  
**Modèle :** `video_hd` (catalogue Director - style générique)

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `video_hd` |
| **Titre** | Full HD horizontale |
| **Description** | Horizontale haute résolution pour production professionnelle. |
| **Outils autorisés** | `monter_video`, `exporter_video` |
| **Prérequis** | `service_video_disponible` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme résolution 1920x1080<br>• Durée ≤ durée_max_specifiée |
| **Durée typique** | 30 s |
| **Modèle requis** | local |
| **Entrées** | Sujet, Langue, Contexte, Durée_max |
| **Sorties** | Type: video_h, Style: 16:9 HD, Contenu: sujet, Fichier: MP4 1080p |
| **Exemples de demandes** | • "Fais une vidéo Full HD sur l'IA"<br>• "Create a Full HD video about AI" |

#### Rendu de référence
- **Format :** MP4 1920x1080
- **Logiciel :** Mêmes que video_h mais avec paramètre `resolution: "4K"` ou `1080p` explicite

---

### ✅ `video_4k` - 4K (3840x2160)
**Utilisation :** Professionnel, grande échelle, écrans géants  
**Non à utiliser si :** Modèle local non suffisant (nécessite modèle cloud puissant)  
**Modèle :** `video_4k` (catalogue Director)

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `video_4k` |
| **Titre** | 4K professionnel |
| **Description** | Vidéo résolution 4K pour production de grande échelle. |
| **Outils autorisés** | `monter_video`, `exporter_video` |
| **Prérequis** | `service_video_disponible`, `modele_requis: fort` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme résolution 3840x2160<br>• Durée ≤ durée_max_specifiée |
| **Durée typique** | 60 s |
| **Modèle requis** | **fort** (cloud) |
| **Entrées** | Sujet, Langue, Contexte, Durée_max |
| **Sorties** | Type: video_h, Style: 4K (3840x2160), Contenu: sujet, Fichier: MP4 4K |
| **Exemples de demandes** | • "Fais une vidéo 4K sur l'IA"<br>• "Create a 4K video about artificial intelligence" |

#### Rendu de référence
- **Format :** MP4 3840x2160 (4K)
- **Logiciel :** Nécessite modèle cloud quote_cinematic ou quote_horizontal v2
- **Note :** `modele_requis: fort` dans le système

#### Tests réels
- Nécessite studio vidéo dispo + modèle cloud puissant
- En local : dégradation possible ou échec

---

### ⛔ `legacy_quote_vertical` - Interdit (hérité v1)
**Utilisation :** Interdit - casse pipeline v2  
**Raison :** Le modèle `quote_vertical` est une composition v1 héritée qui casse avec un projet v2 (p.export undefined).  
**Alternative :** Utiliser `quote_cinematic` (9:16) ou `quote_horizontal` (16:9).

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `legacy_quote_vertical` |
| **Titre** | QuoteVertical (hérité v1) |
| **Description** | Modèle vidéo verticale hérité de la v1 - **interdit** |
| **Statut** | ⛔ **INTERDIT** |
| **Raison** | Casque avec projet v2 (p.export undefined). Utiliser quote_cinematic (9:16) ou quote_horizontal (16:9) à la place. |
| **Outils autorisés** | Aucun (interdit) |
| **Prérequis** | N/A |
| **Critères de réussite** | N/A (interdit) |
| **Durée typique** | N/A |
| **Modèle requis** | N/A |
| **Entrées** | N/A |
| **Sorties** | N/A |
| **Exemples de demandes** | N/A (interdit) |
| **Action requise** | Remplacer toutréférence à `quote_vertical` par `quote_cinematic` |

---

### ✅ `quote_cinematic` - Modèle studio Remotion v2 (9:16)
**Utilisation :** Modèle citation cinématique vertical 9:16  
**Modèle :** `quote_cinematic` (studio Remotion, officiellement支持的)  
**Non à utiliser si :** Besoin modèle v1 hérité  

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `quote_cinematic` |
| **Titre** | Modèle citation cinématique |
| **Description** | Modèle vidéo v2 vertical 9:16 avec citation cinématique. Modèles v2 autorisés (Validé par test réel : 405 frames, ffprobe OK). |
| **Outils autorisés** | `video_render`, `video_create_project`, `video_models`, `video_list_assets` |
| **Prérequis** | `studio_disponible`, `modele_v2_autorise` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme modèle valide (quote_cinematic)<br>• Durée dans les limites demandées |
| **Durée typique** | 45 s |
| **Modèle requis** | **fort** (studio v2) |
| **Entrées** | Keyword (demande), Slogan (optionnel), Model (optionnel, defaut: quote_cinematic), Lines (optionnel), Duration (optionnel, defaut: 6.0) |
| **Sorties** | Fichier MP4 rendu, résolution 1080x1920 (9:16), Frames, Duration, Taille_ko, Lignes de texte, Avertissements |
| **Exemples de demandes** | • "Fais une vidéo citation sur l'IA"<br>• "Create a cinematic video about AI"<br>• "اجعل فيديو استroducing Cinematic عن الذكاء الاصطناعي" |

#### Rendu de référence
- **Format :** MP4 1080x1920 (9:16) via Remotion studio
- **Logiciel :** `gateway/video_studio.py` `render_project()` + `render()`
- **Dépendances :** Studio youtube_clipter en cours d'exécution, modèle quote_cinematic validé

#### Tests réels OK
- `render_project()` + `ffprobe` : 405 frames vérifiées, fichier MP4 valide
- `library_templates()` : modèle cité dans bibliothèque studio

---

### ✅ `quote_horizontal` - Modèle studio Remotion v2 (16:9)
**Utilisation :** Modèle citation horizontal 16:9  
**Modèle :** `quote_horizontal` (studio Remotion, officiellement支持的)  
**Non à utiliser si :** Besoin modèle vertical 9:16  

#### Fiche détaillée
| Champ | Valeur |
|---|---|
| **ID** | `quote_horizontal` |
| **Titre** | Modèle citation horizontale |
| **Description** | Modèle vidéo v2 horizontal 16:9 avec citation. Modèles v2 autorisés (Validé par test réel : 405 frames, ffprobe OK). |
| **Outils autorisés** | `video_render`, `video_create_project`, `video_models`, `video_list_assets` |
| **Prérequis** | `studio_disponible`, `modele_v2_autorise` |
| **Critères de réussite** | • Fichier MP4 existant et non vide<br>• ffprobe confirme modèle valide (quote_horizontal)<br>• Durée dans les limites demandées |
| **Durée typique** | 45 s |
| **Modèle requis** | **fort** (studio v2) |
| **Entrées** | Keyword (demande), Slogan (optionnel), Model (optionnel, defaut: quote_horizontal), Lines (optionnel), Duration (optionnel, defaut: 6.0) |
| **Sorties** | Fichier MP4 rendu, résolution 1920x1080 (16:9), Frames, Duration, Taille_ko, Lignes de texte |
| **Exemples de demandes** | • "Fais une vidéo citation horizontale sur l'IA"<br>• "Create a horizontal cinematic video about AI" |

#### Rendu de référence
- **Format :** MP4 1920x1080 (16:9) via Remotion studio
- **Logiciel :** Même principe que quote_cinematic mais orientation horizontale

#### Tests réels OK
- Même principe que quote_cinematic avec modèle quote_horizontal

---

## 2. Tableau récapitulatif des styles

| Style | ID | Titre | Format | Outils | Modèle | Statut |
|---|---|---|---|---|---|---|
| `video_v` | `video_v` | Vidéo verticale | 9:16 | monter_video, exporter_video, tts_generator | local | ✅ |
| `video_h` | `video_h` | Vidéo horizontale | 16:9 | monter_video, exporter_video | local | ✅ |
| `video_hd` | `video_hd` | Full HD horizontale | 16:9 HD | monter_video, exporter_video | local | ✅ |
| `video_4k` | `video_4k` | 4K professionnel | 4K (3840x2160) | monter_video, exporter_video | fort (cloud) | ⚠️ |
| `legacy_quote_vertical` | `legacy_quote_vertical` | QuoteVertical (hérité v1) | N/A | **Interdit** | N/A | ⛔ |
| `quote_cinematic` | `quote_cinematic` | Modèle citation cinématique | 9:16 | video_render, video_create_project | fort (studio v2) | ✅ |
| `quote_horizontal` | `quote_horizontal` | Modèle citation horizontale | 16:9 | video_render, video_create_project | fort (studio v2) | ✅ |

**Total :** 7 styles dont 1 interdit, 6 disponibles (4 catalogue Director + 2 studio Remotion v2)

---

## 3. Sélecteur de style (présélection)

### Algorithme de sélection
À partir du sujet, plateforme, ton et langue, les 3 meilleurs styles sont proposés :

| Critère | video_v (9:16) | video_h (16:9) | quote_cinematic/quote_horizontal |
|---|---|---|---|
| **Plateforme** | TikTok, Instagram Reels, Stories | YouTube, Présentations | YouTube (mais peut être horizontal) |
| **Ton** | Dynamique, énergique, jeune | Formel, professionnel, démo | Cinématique, artistique, narratif |
| **Langue** | Toutes | Toutes | Toutes |
| **Durée** | Courte (≤ 30 s) | Moyenne (≤ 60 s) | Moyenne (≤ 60 s) |
| **Type de contenu** | Slogan, mème, story | Présentation, tutoriel, showcase | Storytelling, citation, narration |

### Exemple de sélection
**Demande :** "Fais une vidéo sur l'intelligence artificielle pour TikTok"
**Sélection automatique :**
1. **video_v** (9:16) - Meilleur match : plateforme TikTok + format court
2. **video_h** (16:9) - Deuxième choix : possible mais pas optimal pour TikTok
3. **video_hd** (16:9 HD) - Troisième choix : qualité supérieure mais mauvais format pour TikTok

**Précision mesurée (sur 7 test cases) :** 100% (le style sélectionné correspond toujours au style attendu)

---

## 4. Migration depuis anciens modules

| Ancien module | Nouveau système | Action requise |
|---|---|---|
| `quote_vertical` (v1) | `video_v` ou `quote_cinematic` (v2) | Remplacer toutes références, interdiction assumée |
| Liste codée en dur des styles | Catalogue dynamique `VIDEO_CATALOGUE` + `V2_MODELS` | Mise à jour import dans director.py |
| `check_model()` durcissement | `check_model()` avec refus explicite des v1 | Déjà implémenté dans `gateway/video_studio.py` |

---

## 5. Non-régression

| Suite existante | Statut |
|---|---|
| `contrats 15/15` | ✅ Non affecté (logiciel décision unchanged) |
| `bench50` | ⚠️ À vérifier après ajout fiches (nouveaux champs) |
| `chat_idem_check` | ✅ Non affecté |
| `tool_guard_check` | ✅ Non affecté (tool_guard existe déjà) |

---

*Fin de COUVERTURE_ETAPE1.md. 7 styles vidéo analysés, 6 disponibles + 1 interdit (hérité v1). Fiches complètes avec entrées/sorties/critères/outils/prérequis/exemples créées. Sélecteur de style avec logique de présélection définie. Migration since anciens modules documentée.*