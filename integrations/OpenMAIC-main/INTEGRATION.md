# INTEGRATION.md — Intégration de OpenMAIC (ÉTAPE 1)

> **Module** : OpenMAIC — Open Multi-Agent IC (Intelligence Collective)
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Python 3.10+ (à vérifier dans `setup.py` ou `requirements.txt`)
- **Framework** : FastAPI / Typer ou Flask selon configuration
- **Port** : 3007 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
  - Coordination d'agents multiples ; chaque agent peut avoir son propre modèle
- **Dépendances clés** : Voir `requirements.txt` ou `setup.py` (fastapi, uvicorn, httpx, pydantic)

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
  - type: OpenMAIC
    port: 3007
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/open_maic"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service OpenMAIC
      - path: /agents
        method: GET
        description: Liste des agents IA actifs
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique OpenMAIC
OPEN_MAIC_PORT=3007
OPEN_MAIC_SHARED_DIR=shared/open_maic
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "OpenMAIC" in only_list:
    subprocess.Popen([
        sys.executable, "OpenMAIC-main/server.py",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start OpenMAIC-main\server.py --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `OpenMAIC-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/OpenMAIC/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/OpenMAIC/agents` | GET | Liste des agents IA actifs | JSON |
| `/api/OpenMAIC/agents/{id}` | GET | Détails d'un agent spécifique | JSON |
| `/api/OpenMAIC/register` | POST | Enregistre un nouvel agent | JSON `{agent_name, capabilities}` |
| `/api/OpenMAIC/dispatch` | POST | Dispatch une tâche à un agent | JSON `{task, target_agent}` |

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
   (ex. « Service OpenMAIC indisponible sur http://127.0.0.1:3007 »), jamais de trace

### 4.2 Règles spécifiques OpenMAIC

- **Coordination multi-agents** : les agents OpenMAIC communiquent via la gateway
- **Répartition de tâches** : les tâches sont dispatchées aux agents disponibles
- **Consensus** : les agents peuvent voter ou atteindre un consensus sur les décisions
- **Journalisation des actions** : chaque action d'agent est journalisée pour traçabilité
- **Arrêt global** : tous les agents doivent respecter `POST /api/agent/stop`

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app OpenMAIC répond
curl http://127.0.0.1:3007/api/OpenMAIC/status

# 3. Lister les agents
curl http://127.0.0.1:3007/api/OpenMAIC/agents

# 4. Enregistrer un nouvel agent
curl -X POST http://127.0.0.1:3007/api/OpenMAIC/register \
  -H "Content-Type: application/json" \
  -d '{"agent_name":"research_agent","capabilities":"web_search,deep_research"}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `requirements.txt` / `setup.py` réels
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/open_maic/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.