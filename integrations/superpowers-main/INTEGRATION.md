# INTEGRATION.md — Intégration de superpowers (ÉTAPE 1)

> **Module** : superpowers — Application de capacités IA étendues
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Node.js 22 (à vérifier dans `package.json`)
- **Framework** : Express + modules IA personnalisés
- **Port** : 3009 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
  - Capacités IA spéciales, automatisations avancées, workflows puissants
- **Dépendances clés** : Voir `package.json` (express, éventuellement @google/genai ou modules locaux)

## 2. Configuration du connecteur

### 2.1 `config.yaml` — Ajout du connecteur

```yaml
connectors:
  # Connecteurs existants
  - type: llama
    port: 8900
    enabled: true
  - type: payment
    port: 8002
    enabled: false  # Refusé à la déclaration
  # Nouveau connecteur à ajouter :
  - type: superpowers
    port: 3009
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/superpowers"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service superpowers
      - path: /capabilities
        method: GET
        description: Liste des capacités IA disponibles
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique superpowers
SUPERPOWERS_PORT=3009
SUPERPOWERS_SHARED_DIR=shared/superpowers
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "superpowers" in only_list:
    subprocess.Popen([
        sys.executable, "superpowers-main/server.js",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start superpowers-main\server.js --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `superpowers-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/superpowers/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/superpowers/capabilities` | GET | Liste des capacités IA disponibles | JSON |
| `/api/superpowers/execute` | POST | Exécute une capacité IA | JSON `{capability, params}` |
| `/api/superpowers/batch` | POST | Exécute un lot de capacités | JSON `{tasks[]}` |
| `/api/superpowers/status-global` | GET | État de l'arrêt global | JSON |

> **Important** : Toutes les routes doivent lire `LLM_BASE_URL` de l'environnement,
> jamais de chemin dure. En cas d'indisponibilité de la gateway, l'app doit
> basculer sur l'URL directe du serveur llama.cpp et journaliser un avertissement.

## 4. Règles de connexion au système

### 4.1 Règles générales (toutes les apps)

1. **Lire `LLM_BASE_URL`** : chaque app doit lire cette variable d'environnement
   au démarrage. Valeur par défaut = ancienne URL directe de llama.cpp
2. **Si gateway indisponible** : bascule sur URL directe + avertissement dans les logs
3. **Écrire dans `shared/`** : tout fichier produit doit être dans `shared/` (sous-dossier
   autorisé par type d'app : `shared/pdf`, `shared/video`, `shared/code`, `shared/docs`)
4. **Aucun chemin hors `shared/`** : lecture/écriture confinée, vérification `Path.resolve()`
5. **Service indisponible** : texte d'erreur doit nommer le service et le port
   (ex. « Service superpowers indisponible sur http://127.0.0.1:3009 »), jamais de trace

### 4.2 Règles spécifiques superpowers

- **Capacités IA étendues** : l'app dispose de "super-pouvoirs" IA au-delà des
  fonctions de base — peut inclure génération avancée, analyse complexe, etc.
- **Exécution par lot** : plusieurs tâches IA peuvent être exécutées en parallèle ou séquentiellement
- **Gestion de priorité** : les tâches peuvent être priorisées (HIGH > MEDIUM > LOW)
- **Rapports avancés** : génération de rapports détaillés sur les performances IA
- **Hooks d'extension** : l'app peut être étendue avec de nouvelles capacités sans
  modification du code core

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app superpowers répond
curl http://127.0.0.1:3009/api/superpowers/status

# 3. Lister les capacités
curl http://127.0.0.1:3009/api/superpowers/capabilities

# 4. Exécuter une capacité
curl -X POST http://127.0.0.1:3009/api/superpowers/execute \
  -H "Content-Type: application/json" \
  -d '{"capability":"advanced_analysis","params":{"data":"...}}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `package.json` réels et les dépendances
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/superpowers/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.