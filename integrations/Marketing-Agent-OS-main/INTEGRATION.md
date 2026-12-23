# INTEGRATION.md — Intégration de Marketing-Agent-OS (ÉTAPE 1)

> **Module** : Marketing-Agent-OS — Agent IA pour le marketing et les réseaux sociaux
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Node.js 22 (à vérifier dans `package.json`)
- **Framework** : Express + potentiellement des modules IA
- **Port** : 3006 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
  - Peut utiliser Gemini, Groq, ou modèle local selon `.env`
- **Dépendances clés** : Voir `package.json` (express, @google/genai, etc.)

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
  - type: Marketing-Agent-OS
    port: 3006
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/marketing_agents"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service Marketing-Agent-OS
      - path: /campaigns
        method: GET
        description: Liste des campagnes en cours
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique Marketing-Agent-OS
MARKETING_AGENT_PORT=3006
MARKETING_AGENT_SHARED_DIR=shared/marketing_agents
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "Marketing-Agent-OS" in only_list:
    subprocess.Popen([
        sys.executable, "Marketing-Agent-OS-main/server.js",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start Marketing-Agent-OS-main\server.js --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `Marketing-Agent-OS-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/Marketing-Agent-OS/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/Marketing-Agent-OS/campaigns` | GET | Liste des campagnes en cours | JSON |
| `/api/Marketing-Agent-OS/campaigns/{id}` | GET | Détails d'une campagne spécifique | JSON |
| `/api/Marketing-Agent-OS/create-campaign` | POST | Crée une nouvelle campagne | JSON `{theme, channels, duration}` |
| `/api/Marketing-Agent-OS/publish` | POST | Publie sur les réseaux sociaux | JSON `{campaign_id, platform}` |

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
   (ex. « Service Marketing-Agent-OS indisponible sur http://127.0.0.1:3006 »), jamais de trace

### 4.2 Règles spécifiques Marketing-Agent-OS

- **Génération de contenu** : les campagnes de marketing sont générées par le LLM via la gateway
- **Publication sur les réseaux** : utilisation des outils Postiz (port 8002) ou APIs natives
- **Gestion de budget** : les dépenses publicitaires doivent être suivies et limitées
- **Conformité** : les contenu généré doit respecter les règles de marque et les lois en vigueur

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app Marketing-Agent-OS répond
curl http://127.0.0.1:3006/api/Marketing-Agent-OS/status

# 3. Lister les campagnes
curl http://127.0.0.1:3006/api/Marketing-Agent-OS/campaigns

# 4. Créer une campagne
curl -X POST http://127.0.0.1:3006/api/Marketing-Agent-OS/create-campaign \
  -H "Content-Type: application/json" \
  -d '{"theme":"produit nouveau","channels":["twitter","linkedin"],"duration":"7j"}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `package.json` réels et les dépendances
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/marketing_agents/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.