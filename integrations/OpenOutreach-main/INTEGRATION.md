# INTEGRATION.md — Intégration de OpenOutreach (ÉTAPE 1)

> **Module** : OpenOutreach — Agent IA pour la prospection et le développement réseau
> **Statut** : Phase 1 — Configuration et connexion au système
> **Dernière mise à jour** : 2026-11-27

## 1. Résumé de l'application

- **Language** : Node.js 22 (à vérifier dans `package.json`)
- **Framework** : Express + potentiels modules de communication
- **Port** : 3008 par défaut (à vérifier dans `config.yaml`), non conflit avec gateway (8000), pc_app (8080), coderr (8787)
- **LLM Integration** : Consomme LLM via `http://127.0.0.1:8000/api/agent/v1` (gateway) ou URL directe
  - Prospection, relances, suivi de leads
- **Dépendances clés** : Voir `package.json` (express, htmx, éventuellement @google/genai)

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
  - type: OpenOutreach
    port: 3008
    enabled: true
    llm_base_url: "http://127.0.0.1:8000"  # Doit pointer vers la gateway
    # Chemins partagés
    shared_dir: "shared/open_outreach"
    # Routes exposées
    routes:
      - path: /status
        method: GET
        description: Santé du service OpenOutreach
      - path: /leads
        method: GET
        description: Liste des leads en cours
```

### 2.2 Variables d'environnement

Dans `.env` (racine ou dans le dossier de l'app) :

```
# URL de la gateway (requise par toutes les apps)
LLM_BASE_URL=http://127.0.0.1:8000

# Configuration spécifique OpenOutreach
OUTREACH_PORT=3008
OUTREACH_SHARED_DIR=shared/open_outreach
```

### 2.3 Lancement avec le launcher unifié

Dans `start_all.py` ou `start_all.bat`, ajouter :

```python
# start_all.py -- exemple
if "OpenOutreach" in only_list:
    subprocess.Popen([
        sys.executable, "OpenOutreach-main/server.js",
        "--LLM_BASE_URL", "http://127.0.0.1:8000"
    ], env={**os.environ, "LLM_BASE_URL": "http://127.0.0.1:8000"})
```

Ou dans `start_all.bat` :

```batch
:: start_all.bat -- exemple
start OpenOutreach-main\server.js --LLM_BASE_URL http://127.0.0.1:8000
```

## 3. Points d terminaison API (à exposer depuis l'app)

L'app `OpenOutreach-main` doit exposer ces routes minimum pour être utilisable depuis la gateway :

| Route | Méthode | Description | Schéma |
|---|---|---|---|
| `/api/OpenOutreach/status` | GET | Retourne `{"status":"ok","model":"...","ctx":...}` | JSON |
| `/api/OpenOutreach/leads` | GET | Liste des leads en cours | JSON |
| `/api/OpenOutreach/leads/{id}` | GET | Détails d'un lead spécifique | JSON |
| `/api/OpenOutreach/create-lead` | POST | Crée un nouveau lead | JSON `{name, company, email, source}` |
| `/api/OpenOutreach/send-relance` | POST | Envoie une relance par email ou réseaux | JSON `{lead_id, message, channel}` |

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
   (ex. « Service OpenOutreach indisponible sur http://127.0.0.1:3008 »), jamais de trace

### 4.2 Règles spécifiques OpenOutreach

- **Gestion de leads** : les leads sont créés, suivis et qualifiés par l'agent IA
- **Relances automatiques** : les relances par email ou réseaux sociaux sont planifiées
  et envoyées via le LLM et les APIs de messagerie
- **Scoring de leads** : chaque lead reçoit un score de qualification basé sur les
  critères définis et les interactions passées
- **Intégration CRM** : les leads peuvent être synchronisés avec un système CRM externe

## 5. Test de connexion

```bash
# 1. Vérifier que la gateway est démarrée
curl http://127.0.0.1:8000/health

# 2. Vérifier que l'app OpenOutreach répond
curl http://127.0.0.1:3008/api/OpenOutreach/status

# 3. Lister les leads
curl http://127.0.0.1:3008/api/OpenOutreach/leads

# 4. Créer un lead
curl -X POST http://127.0.0.1:3008/api/OpenOutreach/create-lead \
  -H "Content-Type: application/json" \
  -d '{"name":"Entreprise X","company":"Corp X","email":"contact@corpx.com","source":"site web"}'
```

## 6. Honnête listant ce qui reste à faire

- [ ] Vérifier le `package.json` réels et les dépendances
- [ ] Lancer l'app et vérifier les routes `/status`
- [ ] Tester l'intégration LLM via la gateway
- [ ] Ajouter la déclaration dans `config.yaml`
- [ ] Ajouter les scripts de lancement dans `start_all.py` / `start_all.bat`
- [ ] Tester l'annulation globale via `POST /api/agent/stop`
- [ ] Vérifier l'écriture dans `shared/open_outreach/`

---

> **Prochaine étape** : après validation de ces fichiers, lancer l'app en
> mode déconnecté (`LLM_BASE_URL` direct), puis la connecter à la gateway
> et tester les appels réels.