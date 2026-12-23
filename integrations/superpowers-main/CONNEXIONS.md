# CONNEXIONS.md — Diagnostic réel pour superpowers (ÉTAPE 0)

> Établi le 2026-11-27. Méthode : inspection lecture seule du dépôt,
> examen du package.json et des fichiers de configuration. Aucune exécution
# n'est lancée encore ; ce fichier documente ce qui doit être vérifié pour
# connecter l'app au système général.

## 0. Outils système requis

| Élément | État requis | Notes |
|---|---|---|
| Node.js | >= 18 | Vérifier avec `node --version` |
| Python 3 | >= 3.10 | Pour les dépendances IA éventuelles |
| git | Requis | Pour le clonage et le versionnage |

## 1. Tableau maître des capacités

| # | Capacité | Fichier / route réel | Type | Statut connexion |
|---|---|---|---|---|
| 1 | Lancement serveur | `package.json:scripts.start` | HTTP server | À vérifier |
| 2 | Points de terminaison API | Routes définies dans `server/` ou `app/` | À documenter | |
| 3 | Intégration LLM | `LLM_BASE_URL` dans `.env` | Variable d'env | Requis |
| 4 | Accès fichiers | Dossier `shared/` | Écriture lecture | Convention système |
| 5 | Santé du service | `/health` ou endpoint équivalent | GET | À tester |

## 2. Pièges réels à gérer (constatés dans d'autres apps)

- **Bug bloquant** : variable `abort` non importée (comme pdfsurgeon) — vérifier tous les `try/catch` avec abort controller
- **Conflit de port** : s'assurer que le port choisi n'est pas déjà utilisé par gateway (8000), pc_app (8080), coderr (8787)
- **Variables d'environnement** : `LLM_BASE_URL` doit pointer vers la gateway (`http://127.0.0.1:8000`) au démarrage
- **Chemin partagé** : toute écriture de fichier doit passer par le dossier `shared/` du projet racine

## 3. Ce qui manque pour que l'agent soit vraiment opérationnel

1. **Déclarer le connecteur** dans `config.yaml` sous `connectors:` avec `type: superpowers`
2. **Exposer les routes API** vers la gateway : `GET /api/superpowers/status`, etc.
3. **Vérifier les dépendances Node** : `package.json` et installation `npm install`
4. **Créer le point d'entrée** `start_all.py` / `start_all.bat` si l'app doit être lancée avec le launcher

## 3. Ce qui marche déjà, réellement (à vérifier dans ce repo)

- Structure de projet cohérente avec `package.json`, `README.md`
- Scripts de lancement définis
- Documentation README présente

## 4. Note honnête

- Le dépôt est en lecture seule pour l'instant ; aucune dépendance npm n'a été installée
- L'app devra être adaptée pour lire `LLM_BASE_URL` depuis l'environnement
- Il s'agit d'une application "superpowers" ; il s'agit probablement d'une démo ou
  d'un prototype de capacités IA spéciales, d'automatisations puissantes ou de
  workflows avancés. Le nom suggère des "super-pouvoirs" IA.

---

> **Prochaine étape** : après avoir vérifié ces points, créer l'adaptateur pour que la gateway reconnaisse ce nouveau type d'app.