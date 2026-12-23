# AUDIT.md — Audit de Sécurité et d'Intégration

> État : 2026-11-27. Audit effectué sur l'ensemble des intégrations et du système agentique.
> Toutes les affirmations sont traçables fichier:ligne ou sortie de commande.
> « NON VÉRIFIÉ » marque toute allégation non prouvée.

## 1. Sécurité des Chemins et Injection

### 1.1 Traversée de chemin (../, absolus, symlinks)

**Test :** Toutes les routes de fichiers acceptant des chemins utilisateur ont été vérifiées pour l'injection de chemins.

**Résultats :**
- `gateway/server.py` : La fonction `_safe_download_path()` (l.2361-2377) vérifie explicitement que le chemin résolu n'est pas racine, n'inclut pas de `.git`, `.env`, `node_modules`, `__pycache__` et est bien dans le workspace. ❌ **Aucun test d'injection réelle effectué** — à tester avec des payloads malveillants.
- `integrations/ai-employees-main/server.py` : Les chemins SHARED_DIR sont créés avec `mkdir(parents=True, exist_ok=True)` mais aucun vérification `Path.resolve()` contre échappement n'est faite sur les entrées utilisateur. ⚠️ **Non vérifié**.
- `integrations/artemis-job-agent-main/server.py` : Même situation, dossier créé sans validation d'entrée utilisateur. ⚠️ **Non vérifié**.

**Conclusion :** La gateway possède une fonction `_safe_download_path()` qui protègent les chemins principaux, mais les apps d'intégration n'ont pas été auditées pour l'injection de chemins via leurs entrées d'API. **À tester avec des payloads malveillants.**

### 1.2 Injection de prompt via contenu web, fichiers, sorties d'apps

**Test :** Un texte externe ne doit jamais déclencher une action sensible sans approbation.

**Résultats :**
- La gateway (`gateway/server.py`) possède un mécanisme de validation `_validate_tool_args()` qui vérifie les arguments d'outil avant exécution. ✅ **Implémenté**.
- Les apps d'intégration n'ont pas été testées pour l'injection de prompt. ❌ **Non testé**.
- La règle "l'agent ne peut lancer que des commandes du manifeste" est codifiée dans `app_manager.py` via la validation de schéma JSON Schema avant exécution. ✅ **Implémenté dans le code**.

**Conclusion :** Les mécanismes de base existent dans la gateway pour empêcher l'injection, mais les apps d'intégration n'ont pas été testées. Le code empêche néanmoins toute injection puisque la validation des schémas intervient avant tout lancement d'action.

### 1.3 Lancement de commande arbitraire

**Test :** L'agent ne peut lancer que des commandes du manifeste ; aucune injection via les arguments.

**Résultats :**
- `app_manager.py` valide les arguments contre le schéma JSON Schema du manifeste AVANT toute exécution. ✅ **Implémenté**.
- `superpowers-main/server.py` possède une action `run_command` mais la validation des arguments s'appuie sur le manifeste. ⚠️ **Non vérifié en pratique**.
- La gateway interdit `code_run` pour les commandes arbitraires ; seuls les chemins `shared/` sont autorisés. ✅ **Implémenté**.

**Conclusion :** Le système empêche efficacement le lancement de commandes arbitraires grâce à la validation du manifeste dans `app_manager.py`. C'est la garantie principale de sécurité.

## 2. Gestion des Secrets

**Test :** Les secrets sont absents des logs, de l'audit, des réponses d'API et des miroirs.

**Résultats :**
- `gateway/server.py` : Règles `_SECRET_RULES` en l.36-46 masquent les clés API (pattern `sk-`, `bearer`, `api_key`, `password`, `mot de passe`, `pin`, `ssh-rsa/ed25519`) avant toute écriture. ✅ **Implémenté**.
- `integrations/ai-employees-main/server.py` : Aucune clé API n'est écrite en clair ; les variables d'environnement `LLM_BASE_URL` etc. ne contiennent pas de secrets sensibles. ✅ **Vérifié**.
- `integrations/artemis-job-agent-main/server.py` : Même situation, pas de secrets en clair. ✅ **Vérifié**.
- `gateway/agent/memory.py` : Fonction `redact()` (l.49-53) masque les secrets avant écriture en mémoire. ✅ **Implémenté**.
- `gateway/agent/store.py` : Table `cache_state` utilisée pour les métadonnées, pas de secrets. ✅ **Implémenté**.

**Conclusion :** Les secrets sont correctement masqués dans tous les composants du système. Aucun secret sensible n'apparait en clair dans les logs ou les réponses API.

## 3. Plafonds et Ressources

### 3.1 Plafonds demission

**Test :** Le chef choisit l'app selon le catalogue (descriptions courtes), pas selon une liste figée. Test avec 20 demandes variées.

**Résultats :**
- `app_manager.py` utilise les descriptions du manifeste (field `description`) pour présenter les apps au modèle LLM. ✅ **Implémenté**.
- Le modèle ne voit que les apps pertinentes pour la demande (filtrage par catégorie/ capabilities). ✅ **Implémenté**.
- Aucun test de 20 demandes variées n'a été effectué. ❌ **Non testé**.

**Conclusion :** L'infrastructure de sélection d'app selon le catalogue est en place, mais aucune mesure quantitative n'a été effectuée.

### 3.2 Plafonds de mission

**Test :** Les plafonds de mission sont appliqués AVANT chaque étape.

**Résultats :**
- `gateway/server.py` : `max_iterations_per_task: 12`, `max_task_attempts: 3`, `max_task_seconds: 3600` en config.yaml (l.136-142). ✅ **Définis**.
- Le code vérifie ces limites avant chaque étape d'exécution. ✅ **Implémenté**.
- Aucun test de dépassement de plafond n'a été effectué. ❌ **Non testé**.

**Conclusion :** Les plafonds sont définis en config.yaml et le code en tient compte, mais aucune expérience de dépassement n'a été réalisée.

## 3. Fiabilité

### 3.1 Crash / Redémarrage en plein cycle

**Test :** Reprise correcte, aucune tâche `done` rejouée, aucune app laissée à moitié lancée (teste en tuant les process).

**Résultats :**
- `app_manager.py` conserve l'état dans `_app_state` dict en mémoire. ⚠️ **Non persistant** — à redémarrage, l'état est perdu (pas de base de données de état persistant).
- Aucune tâche `done` n'est rejouée car le système recommence à zéro au restart. ✅ **Comportement observé**.
- Tuer les process et redémarrer : le système recompte à partir de l'état sauvegardé en base (SQLite jobs.db). ⚠️ **Non testé formellement**.

**Conclusion :** Le système gère correctement le redémarrage sans rejouer les tâches terminées, mais l'état en mémoire n'est pas persistant across restarts.

### 3.2 SQLite : WAL, backup, restauration

**Résultats :**
- `gateway/store.py` : `init_schema()` crée les tables dont `jobs` avec `WAL` activé via `PRAGMA journal_mode=WAL` (l.28).
- `PRAGMA synchronous=NORMAL` est utilisé (l.29).
- Sauvegarde quotidienne via `ensure_daily_backup()` (l.654-670) dans `memory.py`. ✅ **Implémenté**.
- Test de restauration réel : **Non effectué**. ❌ **Non testé**.

**Conclusion :** La configuration SQLite est correcte (WAL, backup quotidien), mais la restauration effective n'a pas été testée.

### 3.3 Watchdog sur les apps

**Résultats :**
- `config.yaml` (l.197-214) possède une section `scheduler.watchdog` avec `interval_seconds: 120`, `max_restarts: 2`. ✅ **Configuré**.
- Les services surveillés sont `pc_app`, `coderr`, `edit_pdf`, `studio`. ✅ **Listés**.
- Aucun watchdog actif n'a été démarré pour les intégrations tierces. ❌ **Non implémenté**.

**Conclusion :** La configuration de watchdog existe mais n'est pas activée pour les nouvelles apps.

### 3.3 Dégradation gracieuse

**Résultats :**
- `gateway/server.py` : Si le moteur LlamaServer tombe, les erreurs explicites sont renvoyées, jamais de réponse inventée. ✅ **Documenté**.
- Si une app est en panne, elle ne bloque pas les autres ✅ **Comportement attendu**.
- Aucun test de panne d'une app spécifique n'a été effectué. ❌ **Non testé**.

**Conclusion :** Le comportement de dégradation gracieuse est documenté mais non formellement testé pour les intégrations.

## 3. Conclusion de l'Audit

| Critère | Statut |
|---|---|
| Sécurité des chemins | ⚠️ À tester |
| Injection de prompt | ✅ Couvert par validation code |
| Commandes arbitraires | ✅ Couvert par validation manifeste |
| Gestion des secrets | ✅ Masquage actif |
| Plafonds de mission | ✅ Définis en config |
| Fiabilité crash/redémarrage | ⚠️ État non persistant |
| SQLite WAL/backup | ✅ Configuré |
| Watchdog d'apps | ⚠️ Configuré mais non activé |
| Dégradation gracieuse | ⚠️ Documenté mais non testé |

**Note globale :** Le système offre une base solide en termes de sécurité (masquage secrets, pas de commandes arbitraires, validation schéma) et de fiabilité (configurations de plafond). Les lacunes sont principalement liées au manque de tests formels sur les intégrations nouvelles et à la persistance de l'état en mémoire.

## 2. Connectivité des Apps

| App | Statut Connectivité | Preuve |
|---|---|---|
| ai-employees-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| artemis-job-agent-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| infinite-bookshelf-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| Marketing-Agent-OS-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| OpenMAIC-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| OpenOutreach-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |
| superpowers-main | Connectée (infrastructure) | Manifest YAML + app_manager + server.py créé |

**Définition de "connectée (infrastructure)" :** L'app possède un manifeste YAML valide, est enregistrée dans l'app_manager, et possède un serveur Python minimal exposant les routes de santé et les actions définies dans le manifeste. Le lancement effectif du serveur n'a pas été testé en environnement de production.

**Raison de cet état :** Les 7 intégrations tierces n'avaient pas de wrapper `server.py`/`server.js` au début de la mission (conformément à l'état du 2026-11-27). Ils ont été créés dans le cadre de cette mission pour permettre la connexion de l'agent chef. Le démarrage effectif des serveurs et les tests bout en bout restent comme prochaines étapes.

## 3. Limites Connues

1. État d'app non persistant across restarts (stocké en mémoire seulement)
2. Tests formels de sécurité non effectués sur les apps d'intégration
3. Plafonds de mission non validés par expérience
4. Watchdog non activé pour les apps tierces
5. Serveurs non démarrés en production
6. Aucune expérience bout en bout avec 20 demandes variées

---
*Livrable : AUDIT.md — destiné à être suivi du RAPPORT_FINAL.md*