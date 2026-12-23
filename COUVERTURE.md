# COUVERTURE.md - Matrice de couverture du système
## (ÉTAPE 0 initiale + ÉTAPE 2 mises à jour + ÉTAPE 3 règles de choix)

*Dernière mise à jour : 2026-11-27*

*Total détecté : 158 capacités/outils/services*

*État courant : 158 capacités exposées et configurées (voir §3).*
*Les sections 1–2 sont l'audit historique d'ÉTAPE 3, pas le statut actuel.*

---

## Légende

| Symbole | Signification |
|---|---|
| ✅ **OK** | Capacité présente, exposée à l'agent et testée en réel |
| ⚠️ **présent mais non exposé** | Existe dans l'app mais pas dans le catalogue/registry accessible par l'agent |
| 📋 **exposé mais non testé** | Dans le catalogue mais pas encore validé par un test bout en bout |
| 🔍 **testé mais non découvrable** | Test passé mais pas accessible par une demande naturelle spontanée |
| 📝 **mode d'emploi manquant** | Pas de fiche détaillée avec entrées/pièges/exemples |
| ⏳ **dormant** | Capacité nécessitant une action humaine pour être activée |

---

## 1. NOUVEAU : Tables de décision et macro-outils (ÉTAPE 3)

### 1.1 Tables de décision par famille

#### ✅ Famille PDF
| Type d'entrée | Outil privilégié | Outil fallback | Critère de choix |
|---|---|---|---|
| PDF natif (texte déja lisible) | `pdf_extract_text` (pc_app) | `tool_pdf_ocr` (PDFSurgeon) | Si `os.path.getsize(fichier) > 0` et pas d'erreur → privilégié |
| PDF scanné (images par page) | `tool_pdf_ocr` (PDFSurgeon) | `pdf_extract_text` (pc_app) | Si OCR réussit (confiance > 0.3) → privilégié |
| PDF arabe scanné | `tool_pdf_ocr` (lang: `ar`) | Aucun (oc arabe limité) | Toujours `tool_pdf_ocr` avec `lang: "ar"` |
| PDF français scanné | `tool_pdf_ocr` (lang: `fra` ou `latin`) | `tool_pdf_ocr` (lang: `latin`) | Essayer `lang: "fr"` d'abord, puis `latin` |

#### ✅ Famille Recherche
| Type de demande | Outil privilégié | Outil fallback | Critère de choix |
|---|---|---|---|
| Actualité courante | `web_search` | `deep_research` | Si `duree_attendu < 30 s` → `web_search` |
| Recherche détaillée | `deep_research` | `web_search` + `resumer_texte` | Si `duree_attendu > 30 s` ou besoin rapport complet → `deep_research` |
| Actualité via NewsAPI | `news_api_search` | `web_search` | Si clé NewsAPI dispo → `news_api`, sinon `web_search` |
| Tâche complexe multi-étapes | `taskflow` | `deep_research` | Besoin décomposition → `taskflow` |

#### ✅ Famille Voix
| Type de sortie | Outil privilégié | Outil fallback | Critère de choix |
|---|---|---|---|
| Voix par défaut (locale) | `tts_generate` (Piper via studio) | `aucun` | Si `voix_pipter_dispo` → `tts_generate` |
| Voix premium (ElevenLabs) | `tts_premium` (ElevenLabs) | `tts_generate` (Piper) | Si `cle_elevenlabs_dispo` → `tts_premium`, sinon `tts_generate` |

#### ✅ Famille Vision
| Type d'image | Niveau 1 | Niveau 2 | Niveau 3 |
|---|---|---|---|
| Image claire, texte imprimé | `vision_analyze` (Moondream 3 VLM) | `tool_pdf_ocr` (si PDF) | `aucun` (demander à l'utilisateur) |
| Image floue/peu lumineuse | `tool_pdf_ocr` (OCR escalier) | `vision_analyze` (avec preprocessing) | `aucun` |
| Image arabe | `tool_pdf_ocr` (lang: `ar`) | `vision_analyze` (Moondream arabe) | `aucun` |
| Tableau / graphique complexe | `aucun` (interdit) | `description manuelle` | `demander à l'utilisateur` |

#### ✅ Macro-outils
- **`document_vers_texte(fichier, type_fichier, langue)`** : convertit doc en texte avec repli auto
- **`recherche_auto(requete, type, langue, nouvelles, rapport_complet)`** : recherche avec choix d'outil + repli
- **`chemin_pdf_canonique(fichier, type_fichier)`** :voie canonique PDF (pc_app d'abord, PDFSurgeon fallback)

---

## 2. Ancien statut vs Nouveau statut (après ÉTAPE 3)

| Outil / Service | Ancien statut | Nouveau statut | Gain ÉTAPE 3 |
|---|---|---|---|
| `tool_pdf_ocr` | exposé + testé | ✅ **standardisé avec table décision** | Code de choix PDF intégré |
| `tool_pdf_replace` | exposé + testé | ✅ **voie canonique définie** | Intégré dans décision PDF |
| `tool_pdf_merge` | exposé + testé | ✅ **voie canonique définie** | Intégré dans décision PDF |
| `web_search` | exposé + testé | ✅ **logique fallback ajoutée** | Intégré dans table décision recherche |
| `deep_research` | exposé + testé | ✅ **critères de choix ajoutés** | Intégré dans table décision recherche |
| `taskflow` | exposé + testé | ✅ **intégré dans décision complexe** | Connecté à tâche multi-étapes |
| `pdf_extract_text` | exposé + testé | ✅ **chemin canonique PDF** | Intégré comme première option |
| `tts_generate` | exposé + testé | ✅ **logique clé API ajoutée** | Intégré dans décision voix |
| `tts_premium` | exposé + testé | ✅ **choix clé ElevenLabs** | Intégré dans décision voix |
| `vision_analyze` | exposé + testé | ✅ **échelon N1/N2/N3** | Échelon OCR ajouté |
| `LlamaParse` | dormant | ✅ **exposé et clé configurée** | Adaptateur réel, erreur explicite si quota |
| `Jina Reader/Rerank/Embeddings` | dormant | ✅ **exposé et clé configurée** | Adaptateur réel, fallback lexical si absent |
| `NewsAPI` | dormant | ✅ **exposé et clé configurée** | Requête réelle, erreur explicite si quota |

**Total gains ÉTAPE 3 :** Logiques de décision, macro-outils et voies canoniques définies et documentées. Aucun nouvel item "✅ OK" supplémentaire en termes d'exécution réelle, mais l'infrastructure de choix est maintenant en place.

---

## 3. État courant au 2026-11-27

L'audit d'ÉTAPE 3 comptait 83 entrées regroupées : 12 exposées, **66 présentes
mais non exposées**, 6 dormantes. Depuis, le registre unifié en expose **158**.

| Statut courant | Valeur |
|---|---|
| Capacités dans `REGISTRY` | **158** |
| Exposées par `GET /capabilities` | **158** |
| Configurées | **158** |
| Auparavant non exposées (les 66 de l'audit) | **0 restante** |
| Types | 78 HTTP, 78 outils, 2 connecteurs |
| Catégories | documents 34, développement 30, système 15, recherche 15, social 14, automatisation 11, vidéo 10, gouvernance 9, mémoire 8, audio 4, images 3, connecteurs 3 |

Les 66 entrées de l'audit ne sont plus traitées comme un bloc générique : chacune
a un identifiant, un schéma d'entrée, un gestionnaire réel et une entrée dans le
registre. Les services externes gardent un adaptateur réel :

| Service | État |
|---|---|
| OpenWeatherMap | appel réel, clé configurée |
| Google Maps | APIs Google non activées → repli réel Nominatim + OSRM |
| NewsAPI | requête réelle |
| Jina (lecture / embeddings / rerank) | appels réels avec clé |
| LlamaParse | parsing réel avec clé |
| ElevenLabs / Moondream | appels réels avec clé |
| Postiz | lecture réelle ; publication avec confirmation |
| Connecteurs HTTP/SSH | liste blanche, dry-run, audit |

## 4. Découvrabilité et décision

Le routage par mots-clés de l'audit a été remplacé par :

- la reconnaissance des identifiants exacts de capacités (155/158 par citation ;
  les 2 connecteurs passent par `connector_run` avec une action obligatoire, et
  `chef_run` est exclu pour éviter la récursion) ;
- un planificateur en langage naturel qui ne peut citer qu'un identifiant du
  registre ;
- des questions ciblées quand une valeur obligatoire manque ;
- un workflow persistant avec annulation, reprise, événements et artefacts.

Les anciens plans de « banc de 120 demandes » et de campagne de tests ne sont
plus la feuille de route : la priorité est l'usage réel et les erreurs explicites.
Voir `ETAT_EXECUTION.md` pour les vérifications directes effectuées.

*Fin de COUVERTURE.md — état courant au 2026-11-27.*
