# Visualisation du Système dans Miniverse

## Démarrage

### 1. Démarrer le serveur Miniverse

```bash
# Dans E:\my full app
npx @miniverse/server
```

Le serveur démarre sur **http://localhost:4321**

### 2. Connecter tous les agents

```bash
python connecter_agents.py
```

### 3. Visualiser le noyau d'autonomie

```bash
python visualiser_autonomie.py
```

## Agents Visibles dans le Monde Pixel

| Agent | Rôle | Port | État initial |
|-------|------|------|--------------|
| **main-agent** | Assistant Principal - Orchestrateur, heartbeat, inbox, quality gate | 8000 | idle |
| **ai-employees** | Équipe d'agents IA | 3003 | idle |
| **artemis-job-agent** | Agent de recherche d'emploi | 3004 | idle |
| **infinite-bookshelf** | Gestionnaire de bibliothèque | 3005 | idle |
| **Marketing-Agent-OS** | Marketing automatisé | 3006 | idle |
| **OpenMAIC** | Multi-agent IA | 3007 | idle |
| **OpenOutreach** | Prospection automatisée | 3008 | idle |
| **superpowers** | Outils avancés | 3009 | idle |

## Visualisation du Noyau d'Autonomie

### Heartbeat (cœur battant)

Quand votre assistant prend une décision, il apparaît dans le monde pixel :

- **"rien"** → 💤 Dormir (bulle : "En attente d'objectifs")
- **"tâche"** → 🔨 Travailler (bulle : description de la tâche)
- **"preemption"** → ⚡ Urgent (bulle : "Préemption prioritaire")
- **"information"** → ℹ️ Parler (bulle : information reçue)

### Policy Engine (moteur de politique)

Quand une action est bloquée, une bulle rouge apparaît :

- **Action interdite** → 🚫 REFUSÉ : raison du refus
- **Action autorisée** → ✓ Autorisé : confirmation

### Inbox (messages)

Quand vous envoyez un message via `/agent/inbox` :

- **Stop** → 🛑 STOP reçu
- **Priorité** → ⚡ PRIORITÉ
- **Information** → 📩 Nouveau message

## Code d'Intégration

### Fichiers principaux

1. **`gateway/agent/miniverse_adapter.py`** - Adaptateur principal
2. **`connecter_agents.py`** - Connexion des agents
3. **`visualiser_autonomie.py`** - Visualisation du noyau

### Fonctions de l'adaptateur

```python
from gateway.agent.miniverse_adapter import MiniverseAdapter

adapter = MiniverseAdapter(server_url="http://localhost:4321")

# Enregistrer un agent
adapter.enregistrer_agent("mon-agent", "Mon Agent", "Mon rôle")

# Heartbeat
adapter.heartbeat("mon-agent", state="working", task="Ma tâche")

# Parler (bulle de dialogue)
adapter.speak("mon-agent", "Bonjour!")

# Message DM
adapter.message("agent1", "agent2", "Collaborons!")

# Visualiser une décision heartbeat
adapter.visualiser_heartbeat({"action": "tâche", "raison": "Décomposer objectif"})

# Visualiser une décision policy
adapter.visualiser_policy({"autorise": False, "raison": "Niveau 3 bloqué"})

# Visualiser un message inbox
adapter.visualiser_inbox({"type": "stop", "contenu": "Arrêt demandé"})
```

## API Miniverse Utilisée

### POST /api/heartbeat
Garder un agent visible dans le monde.

```json
{
  "agent": "mon-agent",
  "state": "working",  // working, thinking, speaking, idle, sleeping, error, offline
  "task": "Description de la tâche"
}
```

### POST /api/act
Faire parler un agent ou envoyer un message.

```json
{
  "agent": "mon-agent",
  "action": {
    "type": "speak",
    "message": "Bonjour!"
  }
}
```

### GET /api/agents
Lister tous les agents en ligne.

### GET /api/info
Informations sur le serveur.

## Dépannage

### Le serveur ne démarre pas
```bash
# Vérifier si le port 4321 est libre
netstat -ano | findstr :4321
# Arrêter le processus qui utilise le port
taskkill /PID <pid> /F
```

### Les agents ne s'affichent pas
```bash
# Vérifier la connexion
python test_connexion.py
# Reconnecter les agents
python connecter_agents.py
```

### Visualiser les décisions en temps réel
```bash
# Dans un terminal, lancer la visualisation
python visualiser_autonomie.py
# Dans un autre terminal, ouvrir le navigateur
# http://localhost:4321
```

## Architecture

```
Votre Système                    Miniverse
─────────────                    ─────────
Gateway (8000)          ←→      main-agent
  ├── Heartbeat         ←→      💤/🔨/⚡ (bulles)
  ├── Inbox             ←→      📩 (messages)
  ├── Policy Engine     ←→      🚫/✓ (blocs)
  └── Quality Gate      ←→      🧠 (réflexion)

Apps Tierces (3003-3009) ←→     Citoyens pixel
  ├── ai-employees      ←→      👥
  ├── artemis-job-agent ←→      🔍
  ├── infinite-bookshelf←→      📚
  ├── Marketing-Agent-OS←→      📣
  ├── OpenMAIC          ←→      🤖
  ├── OpenOutreach      ←→      📧
  └── superpowers       ←→      ⚡
```

## Prochaines Étapes

1. **Intégrer le heartbeat automatique** : Lancer `heartbeat_cycle()` toutes les N minutes avec visualisation
2. **Visualiser le quality gate** : Afficher les rejets et approbations
3. **Visualiser la réflexion hebdomadaire** : Montrer les résultats vs objectifs
4. **Ajouter des animations** : Faire marcher les agents quand ils travaillent

## Ressources

- **Miniverse GitHub**: https://github.com/ianscott313/miniverse
- **Miniverse Docs**: https://minivrs.com/docs/
- **Licence**: MIT (compatible avec votre projet)