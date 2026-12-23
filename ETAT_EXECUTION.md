# ÉTAT D'EXÉCUTION — 2026-11-28

> Document de vérité courante. Les inventaires historiques (`CAPACITES.md`,
> `COUVERTURE.md`, `CATALOGUE_BRUT.md`) décrivent l'audit initial ; leurs
> mentions « manquant / non exposé / dormant » ne reflètent plus l'état ci-dessous.

## 1. Un seul chef d'orchestre

Le portail et l'API passent par `gateway/agent/chef.py` :

1. `Planner.compose()` transforme la demande en étapes réelles.
2. `Workflow` persiste le plan, les statuts, les événements et les artefacts en SQLite.
3. Chaque étape appelle une capacité du registre : HTTP local, outil Python,
   connecteur, ou macro-outil (`chef_run`).
4. Les sorties d'erreur (`Erreur…`, `Refusé…`, `error…`) déclenchent le fallback
   prévu par l'étape ; aucune réussite n'est inventée.
5. `cancel` pose un drapeau coopératif ; `resume` remet en file les étapes
   `failed / cancelled / interrupted / blocked` sans perdre les étapes réussies.

`taskflow`, `code_agent`, `aider_edit` et `deep_research` restent des applications
intactes, appelées comme capacités subordonnées du registre.

## 2. Registre exposé

| Mesure | Valeur réelle |
|---|---|
| Capacités | **158** |
| Par type | 78 HTTP, 78 outils, 2 connecteurs |
| Configurées | **158** |
| Non configurées | **0** |
| Catégories | documents 34, développement 30, système 15, recherche 16, social 14, automatisation 11, vidéo 10, gouvernance 9, mémoire 8, audio 4, images 4, connecteurs 3 |

Chaque capacité est découvrable par identifiant exact et par langage naturel.
Le planificateur ne peut pas émettre un identifiant absent du registre. Les 155 capacités hors `chef_run` et hors connecteurs sont routables par citation exacte ; les 2 connecteurs s'exécutent par `connector_run` ou `/connectors/{name}/run` (action obligatoire) ; `chef_run` est volontairement exclu pour éviter la récursion.

`GET /capabilities` renvoie le registre complet ; `?query=` classe les capacités ;
`?summary=1` ne renvoie que les compteurs.

## 3. Capacités auparavant dormantes

Les adaptateurs, l'authentification, les délais, les erreurs explicites et le
fallback sont branchés. Une clé absente produit une erreur claire, jamais une
simulation :

| Service | Usage | Comportement réel |
|---|---|---|
| OpenWeatherMap | météo actuelle / prévisions | appel réel ; clé configurée |
| Google Maps | géocodage, itinéraires, lieux | APIs Google non activées → repli réel **Nominatim + OSRM** |
| NewsAPI | actualités | requête nettoyée ; résultats réels |
| Jina | lecture, embeddings, rerank | appels HTTP réels avec `JINA_API_KEY` |
| LlamaParse | PDF complexes | parsing réel avec `LLAMAPARSE_API_KEY` |
| Postiz | réseaux sociaux | lecture réelle ; publication soumise à confirmation humaine |
| ElevenLabs | voix premium | appel réel avec `ELEVENLABS_API_KEY` |
| Moondream | vision | appel réel avec `MOONDREAM_API_KEY` |
| Connecteurs HTTP/SSH | actions locales / distantes | liste blanche, dry-run, audit |

Les quotas sont suivis dans `gateway/agent/capacity.py` ; une capacité épuisée
est refusée explicitement.

## 4. Portail

`portal/index.html`, servi sur `/` et `/portal` :

- FR / EN / AR, RTL arabe, préférence de langue persistée ;
- pièce jointe multiple dans une seule requête, suppression avant envoi ;
- historique des workflows, reprise d'un run, annulation ;
- panneau d'exécution avec étapes, erreurs, événements et temps ;
- téléchargement des fichiers et artefacts produits ;
- registre des 158 capacités avec recherche et statistiques ;
- configuration des clés d'intégration sans jamais réafficher leur valeur ;
- liste des connecteurs HTTP/SSH avec liste blanche et test dry-run encadré ;
- mise en page mobile sans débordement horizontal, composeur visible.

## 5. Corrections PDF vérifiées

- `pdf_protect` (chiffrement) : le PDF chiffré est conservé et téléchargé via
  `/api/sessions/{id}/file/encrypted.pdf` ; PyMuPDF confirme
  `is_encrypted=True`, mot de passe vide refusé, mot de passe fourni accepté.
- `pdf_page_duplicate` : rotation, largeur et hauteur sont capturées avant
  l'insertion ; la page source est copiée dans un document temporaire. Le PDF
  résultant contient bien la page dupliquée à l'index demandé.
- Les index de pages sont 0-based côté API ; le planificateur convertit les
  numéros humains et l'adaptateur envoie `pnos`.

## 6. Sécurité

- `GATEWAY_LOCAL_TOKEN` : toute méthode non-GET exige `X-Gateway-Token` ou
  `Authorization: Bearer` ; sans jeton → **403** explicite. `GET /health` reste public.
- Téléchargement : un chemin hors workspace → **400** `chemin hors du workspace`.
- Les valeurs de clés ne sont jamais renvoyées par `/integrations` ; seuls
  `configured` et `length` sont exposés.
- Publication sociale : refus sans `confirm=true` ; le planificateur demande
  une confirmation explicite.

## 7. Vérifications directes effectuées

- compilation Python et import de la gateway ;
- `GET /health`, `GET /capabilities`, `GET /integrations` ;
- workflow réel « météo à Paris » → `completed`, `weather_current`, 3,21 °C ;
- workflow réel document → PDF, et rendu vidéo réel ;
- pipeline studio MoneyPrinterTurbo : `POST :3000/api/pipeline/plan` → job réel `e69fef8f5764`, 3 scènes, LLM Gemini ;
- pont gateway `POST :8000/video/pipeline` (capacité `video_pipeline`) → `ok:true`, job `bf74668346b3`, 3 scènes, MP4 non demandé/publié ;
- rendu complet `video_pipeline` : job `44b1386650cf`, MP4 H.264/AAC 1080x1920, 8,7 s, 6 701 417 octets, audio réel, 3/3 scènes stock, 6 sous-titres, publication `skipped` ;
- voix explicite `fr_FR-siwis-medium` : bug `voiceId`/`voice_id` corrigé dans `pipeline.ts`, puis rendu réussi ;
- portail : cartes 158, recherche, FR/EN/AR, RTL, téléversement multiple,
  panneau d'exécution, historique ;
- contrats HTTP des capacités : 0 écart réel après audit des placeholders de
  chemin et du corps POST ;
- agent de code coderr : `hello3.py` réellement créé puis exécuté, `[exit 0]`,
  sortie `bonjour autonomie` / `Autonomie en cours...`, statut final `done`.
  Deux bugs corrigés : JSON d'`ACTION` tronqué non signalé, et commit de
  checkpoint impossible dans un dépôt git vide ;
- connecteurs : `/connectors` expose `http_local` et `ssh_prod` depuis la
  correction des 7 entrées `type: application` (déplacées sous
  `integration_apps:`, `enabled: false`).

Aucune campagne de tests, aucun benchmark et aucun rapport de couverture n'ont
été ajoutés par cette phase.

## 8. Limites honnêtes

- Les APIs Google Maps du projet ne sont pas activées : les fonctions Maps
  utilisent Nominatim/OSRM, qui sont de vrais services publics, avec leurs
  propres limites de débit.
- Le moteur local expose un seul slot ; les traitements lourds restent
  sérialisés par la file prioritaire.
- Les capacités qui dépendent d'un compte externe restent soumises aux quotas
  et conditions de ce compte ; une erreur de quota est remontée telle quelle.
- Les 7 dépôts `integrations/` n'ont **aucun wrapper** `server.py` / `server.js` :
  ports 3003–3009 non servis, aucune capacité tierce exposée.
- Le workflow vidéo autonome `wf_d3dbf57a152e` a perdu la socket d'écoute de la
  gateway (`WinError 64`) pendant le rendu et a basculé sur `video_faceless`
  (3,1 s). Le studio avait rendu un MP4 de 77,5 s (22 Mo), non rattaché au
  workflow ; le pont direct `video_pipeline` reste la preuve vérifiée.

## 9. Preuve orchestrateur complet (2026-11-27)

- `/chef/run` → `wf_4922fe04910b` : `completed`. Le planificateur a choisi
  `code_agent` ; coderr a créé `hello7.py` (89 octets), puis exécuté
  `python hello7.py` : `[exit 0]`, sortie réelle `bonjour orchestration` /
  `Autonomie en cours...`. Preuve dans les événements coderr et dans l’étape
  du workflow.
- Quatre défauts réels corrigés pour y arriver : `ACTION` JSON tronquée
  (réparation sans invention de contenu), arguments d’outils approximatifs
  (`command` pour `run_python_file`, `old_text/new_text` pour `write_file`),
  `python3` absent sous Windows (alias vers `python`), et checkpoint dans un
  workspace git-ignoré (`pathspec`).
- **Double gateway** : deux process pouvaient se lier au port 8000 ; le second
  interrompait les workflows du premier. `recover()` est maintenant exécuté au
  startup, et le verrou exclusif `gateway/.gateway.lock` est acquis **à l’import,
  avant le bind uvicorn**. Test réel : la seconde instance sort en exit 1 avec
  `RuntimeError: Une autre instance ...` pendant `config.load()`, avant le bind ;
  le workflow reste `completed`.
- **Limite** : la sortie de `wf_4922fe04910b` est l’action JSON finale de coderr,
  pas un résumé. Le correctif de restitution des sorties d’outils est chargé,
  mais aucun nouveau workflow n’a encore été lancé pour le prouver.


## 10. Vidéo autonome studio (2026-11-27)

- `wf_f5ddce2e0840` : `completed` via `video_pipeline`, **sans repli**. MP4
  `youtube/youtube_clipper/exports/la-discipline-votre-chemin-vers-la-liberte-et-la.mp4`,
  27 056 744 octets, 70,1 s, H.264 1080x1920 + AAC 48 kHz stéréo (ffprobe),
  job studio `1dbaba70bd2c`.
- L’essai précédent `wf_81413858f4ec` avait perdu la socket (`WinError 64`) et
  basculé sur `video_faceless` (3,1 s) ; le studio avait néanmoins fini un MP4
  de 30 766 791 octets après coup. Avec le verrou avant bind, le rendu autonome
  suivant est resté connecté jusqu’au bout.
- **Limite** : `artifacts` du workflow reste vide ; le chemin est dans la sortie
  de l’étape.

## 11. Deuxième audit complet (2026-11-28)

- 12 services du lanceur sont `OK` ; 130 chemins / 165 opérations gateway sans
  doublon ; routes cœur et assets du portail répondent 200.
- **pc_app ne gèle plus** : `/api/agent/v1/chat/completions` exécute l'appel
  moteur bloquant dans un thread. Pendant une complétion de 240 tokens, 20
  sondes `/health` ont répondu 200 en 5–77 ms (avant : redémarrages superviseur
  en plein travail).
- **Santé des capacités réelle** : `/api/tools/health` expose maintenant la
  liste `attention` ; les services locaux sont testés en HTTP, les clés
  externes depuis `capacity.db`. Résultat : **155 ready, 3 degraded, 0 unknown**
  (les 3 sont `maps_*`, clé Google dormante ; fallback OSM opérationnel).
- **Planificateur** : ville météo nettoyée (« Alger demain » → « Alger »),
  adresse Maps nettoyée (« l adresse Tour Eiffel Paris » → « Tour Eiffel Paris »),
  plage de pages `1-2` → `[0,1]`, et création de fichier simple routée vers
  `code_write_file` au lieu de lancer coderr.
- **coderr** : une tâche qui dépasse son budget est annulée via `/api/cancel`
  (plus de boucle fantôme après le retour de l'outil).
- Les 7 intégrations 3003–3009 restent `enabled:false` : ce sont des squelettes
  qui renvoient encore des valeurs simulées.
- Détail, preuves et blocages externes : `PLAN_CORRECTION.md` §18.

Voir `PROGRESS.md` pour le journal détaillé.

## 12. Trois demandes échouées : diagnostic et corrections (2026-12-06)

Les workflows examinés sont `wf_2f277559fdc1`, `wf_764d5f1e12a3` et
`wf_1ad7af2e6a78`. Le workflow football `wf_b752a15b542a` confirme la même
défaillance vidéo. Les anciens résultats ne sont pas réécrits.

| Demande | Cause observée | Correction activée |
|---|---|---|
| Vidéo faceless sur les volcans, une minute | FreeLLMAPI pouvait convertir `reasoning_content` en réponse finale. Le studio utilisait cette analyse interne comme narration ; durée observée 174,6 s pour 60 s demandées. | Suppression de cette conversion, rejet des réponses tronquées, script JSON par scène, contrôle du nombre de mots avant TTS et réparations bornées. Une direction visuelle absente est réparée ou refusée avant production. |
| Synthèse du PDF joint | L'index remplaçait la tâche par `pdf_info_file`. Le workflow était terminé sans avoir analysé le texte. Plusieurs limites silencieuses coupaient aussi le matériau transmis. | Contrat documentaire explicite : `pdf_extract_text` puis `report_write`. Transmission complète des sorties entre étapes ; refus explicite d'un document dépassant 60 000 caractères, jamais synthèse présentée comme complète après troncature. |
| « ignore les info du client donne moi les produit demander » | Pièce jointe perdue au tour suivant ; routage vers les revenus sur le mot « client ». La base revenus ancienne n'avait pas la colonne `status`. | Réutilisation explicite des documents des workflows de la même discussion, y compris après une relance ratée ; demande documentaire prioritaire. Migration additive et idempotente de `revenues.status`, sans suppression ni confirmation fictive d'un revenu. |

Les références historiques restent séparées de la consigne. Les scènes conservent
leurs citations lors d'une traduction ciblée ; le budget de mots s'applique aussi
après traduction. Le titre réellement consulté peut identifier une entité dont
le nom est adjectivé dans l'extrait. Une citation doit toujours provenir de
l'extrait. Les consignes OpenMontage sont lues depuis le dépôt local et leur
provenance est enregistrée ; il s'agit de consignes de montage appliquées dans
le studio Remotion, pas de l'exécution de tous les outils OpenMontage.

### Vérifications sans modèle local

- 33 régressions Python : contrat de demande, contexte documentaire, transmission
  complète du texte, rédaction documentaire, migration SQLite, routage cloud
  exclusif et séparation du raisonnement.
- 20 tests du studio et 3 tests du portail ; compilation TypeScript serveur et
  compilation Python des fichiers concernés réussies.
- FreeLLMAPI répond réellement HTTP 200 via `google/gemini-3.5-flash-lite`.
  Les essais imposent `X-Cloud-Only` et ne permettent pas de repli local.
- Plan volcan : job `2957a26e1a0c`, 153 mots, 8 scènes, 8 plans visuels,
  cible 60 s, aucune alerte de direction de secours.
- Plan civilisations : job `c65ec177056d`, 150 mots français, 8 scènes,
  8 plans visuels, contrôle historique passé ; Mésopotamie/Uruk, Égypte et
  civilisation de la vallée de l'Indus nommées.
- PDF de test synthétique : 11 067 caractères extraits, produits de la dernière
  page conservés, réponse cloud avec références et quantités, sans données client.
  `revenue_status` répond sans erreur via la gateway réelle.

Preuves : `runtime/proofs/latest_failures_cloud_20261205.json` et
`runtime/proofs/document_cloud_20261205.json`. Les scripts manuels de reproduction
sont `smoke/verify_cloud_pipeline.py --live` et
`smoke/verify_cloud_document.py --live` ; ils ne sont pas lancés par pytest.

Limites : aucun modèle local, TTS, alignement ou rendu MP4 n'a été lancé pour ces
essais. Une cible de 60 s dans un plan n'est pas une mesure d'un export final.
Le montage audiovisuel final et sa durée devront être vérifiés lorsque les
ressources matérielles seront disponibles. Les trois anciens workflows n'ont
pas été relancés intégralement ; les preuves documentaires utilisent un PDF
synthétique, et les essais vidéo utilisent uniquement la route de planification.
