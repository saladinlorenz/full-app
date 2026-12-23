# INTEGRATION.md — Intégration de ai-employees (ÉTAPE 1)

> **Module** : ai-employees — Gestion d'employés IA, planning, ressources humaines
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Python 3.10+ (ou Node.js selon sous-partie)
- **Framework** : FastAPI / Typer ou Flask selon configuration
- **Port** : 3003 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
- **Dépendances clés** : Voir `requirements.txt` ou `package.json`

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
  - type: ai-employees
    port: 3003
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/ai_employees"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service ai-employees
      - path: /jobs
        method: GET
        description: Liste des jobs en cours
      - path: /jobs/{id}
        method: GET
        description: État d'un job spécifique
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique ai-employees
AI_EMPLOYEES_PORT=3003
AI_EMPLOYEES_SHARED_DIR=shared/ai_employees
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "ai-employees" in only_list:
    subprocess.Popen([
        sys.executable, "ai-employees-main/server.py",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start ai-employees-main\server.py --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `ai-employees-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/ai-employees/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/ai-employees/jobs` | GET | Liste des jobs en cours | JSON |
| `/api/ai-employees/jobs/{id}` | GET | État détaillé d'un job | JSON |
| `/api/ai-employees/create` | POST | Crée un nouveau job | JSON `{topic, mission}` |
| `/api/ai-employees/chat` | POST | Chat completion | JSON `{messages}` |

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
   (ex. « Service ai-employees indisponible sur http://127.0.0.1:3003 »), jamais de trace

### 4.2 Règles spécifiques ai-employees

- **Budget d'appels LLM** : suivre les quotas depuis la gateway
- **Journalisation** : chaque action doit être journalisée dans `logs/agent-actions.jsonl` formaté
- **Arrêt global** : l'app doit respecter `POST /api/agent/stop` et `POST /api/agent/resume`
- **Confirmation utilisateur** : les actions destructives doivent demander confirmation via
  le portail avant exécution

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app ai-employees répond
curl http://127.0.0.1:3003/api/ai-employees/status

# 3. Tester un job rapide
curl -X POST http://127.0.0.1:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"kind":"sleep","params":{"seconds":2},"app":"ai-employees"}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `package.json` / `requirements.txt` réels
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/ai_employees/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.