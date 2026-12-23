# INTEGRATION.md — Intégration de infinite-bookshelf (ÉTAPE 1)

> **Module** : infinite-bookshelf — Bibliothèque de livres numériques interactifs
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Node.js 22 (à vérifier dans `package.json`)
- **Framework** : Express + React ou similaire
- **Port** : 3005 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
  - Peut utiliser Google GenAI (`@google/genai`) comme le studio youtube, ou modèle local
- **Dépendances clés** : Voir `package.json` (remotion, @google/genai, express, react)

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
  - type: infinite-bookshelf
    port: 3005
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/infinite_books"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service infinite-bookshelf
      - path: /books
        method: GET
        description: Liste des livres disponibles
      - path: /books/{id}
        method: GET
        description: Détails d'un livre spécifique
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique infinite-bookshelf
INFINITE_BOOKS_PORT=3005
INFINITE_BOOKS_SHARED_DIR=shared/infinite_books
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "infinite-bookshelf" in only_list:
    subprocess.Popen([
        sys.executable, "infinite-bookshelf-main/server.js",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start infinite-bookshelf-main\server.js --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `infinite-bookshelf-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/infinite-bookshelf/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/infinite-bookshelf/books` | GET | Liste des livres disponibles | JSON |
| `/api/infinite-bookshelf/books/{id}` | GET | Détails d'un livre spécifique | JSON |
| `/api/infinite-bookshelf/search` | POST | Recherche dans les livres | JSON `{query}` |
| `/api/infinite-bookshelf/summarize` | POST | Résigénère un extrait de livre | JSON `{text, max_length}` |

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
   (ex. « Service infinite-bookshelf indisponible sur http://127.0.0.1:3005 »), jamais de trace

### 4.2 Règles spécifiques infinite-bookshelf

- **Recherche de texte** : utiliser les capacités de recherche du LLM via la gateway
- **Résumé automatique** : les extraits de livre peuvent être résumés via `LLM_BASE_URL`
- **Génération de contenu** : de nouveaux contenus littéraires peuvent être générés
  par le LLM et stockés dans `shared/infinite_books/`
- **Cache de résultats** : les résultats de recherche/resumé doivent être mis en cache
  pour éviter les appels répétés au LLM

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app infinite-bookshelf répond
curl http://127.0.0.1:3005/api/infinite-bookshelf/status

# 3. Lister les livres
curl http://127.0.0.1:3005/api/infinite-bookshelf/books

# 4. Rechercher un terme
curl -X POST http://127.0.0.1:3005/api/infinite-bookshelf/search \
  -H "Content-Type: application/json" \
  -d '{"query":"prophétie"}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `package.json` réels et les dépendances
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/infinite_books/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.