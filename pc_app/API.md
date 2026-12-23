# 📡 Guide API — Local Chat

> [!IMPORTANT]
> **Base URL** : `http://localhost:8080` (ou l'IP réseau, ex. `http://192.168.1.x:8080`)  
> Si un **PIN** est configuré, ajoute l'en-tête `X-PIN: ton_pin` à **chaque requête** `/api/*`.

---

## 🔐 Authentification (si PIN activé)

```bash
# Vérifier le PIN
curl -X POST http://localhost:8080/api/auth \
  -H "Content-Type: application/json" \
  -d '{"pin": "1234"}'
```
```json
{"ok": true, "protected": true}
```

---

## ⚙️ Infos & État

### Infos générales (modèles, RAM, config)
```bash
curl http://localhost:8080/api/info
```

### État du moteur (modèle actif, mémoire, CPU)
```bash
curl http://localhost:8080/api/status
```
```json
{
  "running": true,
  "loading": false,
  "model": "Qwen3-0.6B-Q4_K_M.gguf",
  "context": 8192,
  "threads": 4,
  "ram_mb": 512
}
```

### Statistiques (tokens, débit, uptime)
```bash
curl http://localhost:8080/api/stats
```

### Liste des modèles disponibles
```bash
curl http://localhost:8080/api/models
```

---

## 🚀 Chargement du moteur

### Charger un modèle
```bash
curl -X POST http://localhost:8080/api/load \
  -H "Content-Type: application/json" \
  -d '{
    "model": "Qwen_Qwen3-0.6B-Q4_K_M.gguf",
    "threads": 4,
    "context": 8192,
    "flash_attn": true,
    "disable_thinking": false
  }'
```

> [!NOTE]
> - `model` : nom du fichier `.gguf` dans le dossier `models_gguf/`
> - `mmproj` : *(optionnel)* projecteur vision (ex. `mmproj-BF16.gguf`)
> - `context` : 512 à 32768 tokens
> - **La requête bloque jusqu'à ce que le modèle soit prêt** (peut prendre 30–300 s)

### Décharger le moteur
```bash
curl -X POST http://localhost:8080/api/unload
```

### Redémarrer avec les mêmes réglages
```bash
curl -X POST http://localhost:8080/api/restart
```

---

## 💬 Chat (SSE streaming)

`POST /api/chat` — Réponse en **Server-Sent Events** (flux OpenAI-compatible).

```bash
curl -X POST http://localhost:8080/api/chat \
  -H "Content-Type: application/json" \
  -N \
  -d '{
    "messages": [
      {"role": "user", "content": "Explique-moi les trous noirs en 3 phrases."}
    ],
    "temperature": 0.7,
    "max_tokens": 512,
    "top_p": 0.95
  }'
```

### Avec historique multi-tour
```json
{
  "messages": [
    {"role": "user",      "content": "Qu'\''est-ce que Python ?"},
    {"role": "assistant", "content": "Python est un langage de programmation..."},
    {"role": "user",      "content": "Et Rust ?"}
  ]
}
```

### Avec recherche web activée
```json
{
  "messages": [{"role": "user", "content": "Actualités IA aujourd'hui ?"}],
  "web_search": true
}
```

### Avec image (vision)
```json
{
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "Décris cette image."},
      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/..."}}
    ]
  }]
}
```

> [!NOTE]
> Le modèle doit avoir été chargé **avec un `mmproj`** pour traiter les images.

### Lecture du flux SSE en Python
```python
import requests, json

resp = requests.post(
    "http://localhost:8080/api/chat",
    json={"messages": [{"role": "user", "content": "Bonjour !"}]},
    stream=True,
    timeout=(15, 600),
)

for line in resp.iter_lines():
    if not line:
        continue
    line = line.decode("utf-8")
    if line.startswith("data:"):
        chunk = line[5:].strip()
        if chunk and chunk != "[DONE]":
            obj = json.loads(chunk)
            choices = obj.get("choices", [])
            if choices:
                delta = choices[0].get("delta", {})
                print(delta.get("content", ""), end="", flush=True)
```

---

## 🔧 Configuration

### Lire la configuration
```bash
curl http://localhost:8080/api/config
```

### Modifier la configuration
```bash
curl -X PUT http://localhost:8080/api/config \
  -H "Content-Type: application/json" \
  -d '{
    "system_prompt": "Tu es un expert en Python. Réponds uniquement en code.",
    "temperature": 0.3,
    "max_tokens": 1024,
    "top_p": 0.9,
    "history_messages": 12
  }'
```

Réglages de recherche web disponibles dans la même configuration :

| Clé | Défaut | Rôle |
|---|---|---|
| `web_search_depth` | `2` | Profondeur de recherche (0 rapide → 3 très profond : plus de requêtes, plus de tours). |
| `web_search_results` | `8` | Nombre de sources ciblées par réponse. |
| `web_search_pages` | `3` | Pages téléchargées et lues localement. |
| `web_search_timeout` | `8` | Délai max par requête (secondes). |
| `web_search_relay` | `true` | Autorise le relais r.jina.ai si DuckDuckGo bloque. |
| `web_search_planner` | `true` | Planification des requêtes par le modèle local (mots-clés multilingues, angles variés, contexte géographique : Algérie → arabe, Israël → hébreu, technique → anglais). |
| `web_search_research_rounds` | `4` | Nombre de tours d'itération du Deep Research (2–6). |
| `web_search_research_budget` | `240` | Durée maximale d'un Deep Research en secondes (60–600). À l'épuisement du budget, les notes déjà récoltées sont consolidées en rapport partiel. |

La recherche s'arrête dès que : les N tours sont terminés, plus aucune lacune à
explorer, aucune source trouvée, le budget est épuisé, une erreur survient, ou
l'utilisateur annule (re-cliquer sur le bouton Deep Research, ou
`POST /api/research/cancel`).

---

## 🌐 Recherche web

```bash
curl "http://localhost:8080/api/web/search?q=intelligence+artificielle+2026"
```

Paramètres optionnels : `max_results` (4–12, défaut `web_search_results`), `pages` (1–5),
`depth` (0–3, défaut `web_search_depth`). La réponse inclut `queries` (les requêtes
réellement envoyées aux moteurs), `plan` (`"llm"` si le modèle local a planifié les
requêtes, sinon `"heuristique"`) et `stats` (candidats, pages lues, tours).

### Tester une instance SearXNG
```bash
curl "http://localhost:8080/api/web/searxng/test?url=http://127.0.0.1:8888"
```

---

## 🔬 Deep Research (enquête OSINT)

Enquête pilotée par le modèle local : le LLM joue le **chef d'enquête**, les outils
réseau fournissent les preuves — **aucune clé API**. L'enquête classe la demande en
**mission**, enchaîne des **actions d'outils** (WHOIS/RDAP, DNS, TLS/CT, IP/ASN,
Wayback Machine, lecture de page), puis rédige un **dossier** structuré avec un verdict
de confiance. Nécessite un modèle chargé ; peut durer plusieurs minutes.

### Missions
`auto` (défaut : classification par le modèle local, repli heuristique) ou l'une des 10 :
`personne`, `entreprise`, `site`, `evenement`, `media`, `affirmation`, `fraude`,
`reseau`, `historique`, `decision`. Le nombre d'actions est borné (6 à 18 selon
`web_search_research_rounds`) et le budget `web_search_research_budget` s'applique
(dossier partiel à l'épuisement).

### Lancer une enquête
```bash
curl -X POST http://localhost:8080/api/research \
  -H "Content-Type: application/json" \
  -d '{"query": "ce domaine vend des faux medicaments ?", "mission": "auto"}'
```
Réponse : `{"id": "res-…", "question": "…", "mission": "auto", "status": "running"}`.
Mission inconnue → 400 ; modèle non chargé ou enquête déjà en cours → 409.
Un seul tour à la fois.

### Suivre l'avancement
```bash
curl http://localhost:8080/api/research/status
```
`state` contient notamment :

| Champ | Rôle |
|---|---|
| `mission`, `mission_label` | Mission retenue (clé et libellé). |
| `verdict` | Niveau de confiance final (voir ci-dessous). |
| `actions` | Actions d'outils jouées : `n`, `tool`, `label`, `reason`, `summary` (tronqués pour l'affichage). |
| `entities`, `timeline` | Entités/relations (`a`, `relation`, `b`) et chronologie (`date`, `event`, `source`). |
| `notes`, `sources` | Notes sourcées et sources numérotées — drapeau `confirmed` quand ≥ 2 domaines indépendants confirment le fait. |
| `events` | Étapes détaillées : `mission`, `brief`, `action`, `verdict`, `done`, `step`, `warn`, `error`, `cancelled`… |
| `report` | Dossier Markdown final. |

### Le dossier
`report` suit une structure fixe : `# Dossier d'enquête`, `## Verdict`,
`## Question initiale`, `## Faits établis`, `## Chronologie`, `## Entités et relations`,
`## Contradictions`, `## Signaux d'alerte`, `## Ce qui reste inconnu`, `## Sources`.

**8 niveaux de confiance** : `Confirmé`, `Probable`, `Possible`, `Non confirmé`,
`Contradictoire`, `Hors contexte`, `Obsolète`, `Faux` (mention ramenée à l'un de ces
8 niveaux quelle que soit la formulation du modèle).

### Annuler
```bash
curl -X POST http://localhost:8080/api/research/cancel
```

---

## 📋 Grande tâche (TaskFlow)

Orchestrateur de tâches : on confie une **grande tâche** ; le modèle local décide
s'il la décompose (2 à `taskflow_max_tasks` sous-tâches) ou non (tâche directe),
puis exécute les sous-tâches **une par une**. Chaque sous-tâche de type
`rechercher` interroge le moteur web ; après chaque étape le modèle peut **ajouter**
une sous-tâche ou en **abandonner** une (plan vivant). Une synthèse finale est
générée et enregistrée dans `workspace/taches/<id>-<slug>.md`. Un seul flux à la fois.

### Lancer une grande tâche
```bash
curl -X POST http://localhost:8080/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"task": "Prépare un dossier complet sur les LLM locaux : acteurs, modèles, tendances 2026"}'
```
Réponse : `{"id": "task-…", "task": "…", "status": "running"}`.

### Suivre l'avancement
```bash
curl http://localhost:8080/api/tasks/status
```
`state.tasks` est la checklist (`todo` / `running` / `done` / `skip`) avec les
résultats tronqués, `state.events` détaille `plan`, `task_start`, `task_done`,
`web`, `revised` (ajouts/abandons)…, `state.report` la synthèse finale Markdown.

### Annuler
```bash
curl -X POST http://localhost:8080/api/tasks/cancel
```

---

## 📁 Fichiers (espace de travail)

### Lister les fichiers
```bash
curl http://localhost:8080/api/files
```

### Lire un fichier
```bash
curl "http://localhost:8080/api/files/content?path=notes.md"
```

### Créer/modifier un fichier
```bash
curl -X POST http://localhost:8080/api/files/save \
  -H "Content-Type: application/json" \
  -d '{"path": "notes.md", "content": "# Mes notes\n\nContenu ici."}'
```

### Uploader un fichier (binaire)
```bash
curl -X POST http://localhost:8080/api/files/upload \
  -F "file=@document.txt"
```

### Télécharger un fichier
```bash
curl "http://localhost:8080/api/files/download?path=notes.md" -o notes.md
```

### Supprimer un fichier
```bash
curl -X DELETE "http://localhost:8080/api/files?path=notes.md"
```

### Créer un dossier
```bash
curl -X POST http://localhost:8080/api/files/folder \
  -H "Content-Type: application/json" \
  -d '{"path": "projets/mon_dossier"}'
```

---

## 📄 PDF & OCR

### État de PyMuPDF / RapidOCR
```bash
curl http://localhost:8080/api/pdf/status
```

### Extraire du texte (synchrone, ≤ quelques pages)
```bash
curl -X POST "http://localhost:8080/api/pdf/extract?mode=auto&dpi=200&lang=ar" \
  --data-binary @livre.pdf \
  -H "Content-Type: application/pdf"
```

| Paramètre | Valeurs | Description |
|-----------|---------|-------------|
| `mode`    | `auto`, `ocr`, `text` | `auto` = texte natif d'abord, puis OCR |
| `dpi`     | `150`, `200`, `300` | Résolution OCR (200 recommandé) |
| `lang`    | `ar`, `latin` | Langue du texte |
| `pages`   | `1-20,25` | Plages de pages (vide = toutes) |
| `enhance` | `true/false` | Améliorer contraste des scans |

### Extraction en tâche de fond (gros fichiers)
```bash
# 1. Lancer le job
curl -X POST "http://localhost:8080/api/pdf/jobs?name=livre.pdf&mode=ocr&dpi=200&lang=ar" \
  --data-binary @livre.pdf \
  -H "Content-Type: application/pdf"
# → {"job_id": "abc123", ...}

# 2. Suivre la progression
curl http://localhost:8080/api/pdf/jobs/abc123

# 3. Annuler si besoin
curl -X DELETE http://localhost:8080/api/pdf/jobs/abc123
```

---

## 💾 Conversations (SQLite)

```bash
# Lister
curl http://localhost:8080/api/conversations

# Récupérer une conversation
curl http://localhost:8080/api/conversations/CONV_ID

# Créer ou mettre à jour
curl -X PUT http://localhost:8080/api/conversations/CONV_ID \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Ma conversation",
    "messages": [
      {"role": "user", "content": "..."},
      {"role": "assistant", "content": "..."}
    ]
  }'

# Supprimer
curl -X DELETE http://localhost:8080/api/conversations/CONV_ID

# Importer plusieurs conversations
curl -X POST http://localhost:8080/api/conversations/import \
  -H "Content-Type: application/json" \
  -d '{"conversations": [...]}'
```

---

## 📋 Journaux

```bash
# Lire les logs (incrémentiels)
curl "http://localhost:8080/api/logs?since=0&limit=100"

# Vider les logs
curl -X DELETE http://localhost:8080/api/logs
```

---

## 🖥️ Système & Matériel

```bash
# Infos CPU, RAM, GPU + recommandation de modèle
curl http://localhost:8080/api/system
```

---

## 🔗 Moteur llama.cpp (accès direct via proxy)

Le moteur tourne sur `127.0.0.1:8900` mais l'application le proxifie :

```bash
# Chat compatible OpenAI (non-streaming)
curl -X POST http://localhost:8080/api/agent/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "local",
    "messages": [{"role": "user", "content": "Bonjour"}],
    "stream": false,
    "temperature": 0.7
  }'
```

> [!TIP]
> Tu peux pointer n'importe quel outil compatible OpenAI (LangChain, OpenAI SDK Python, etc.) vers `http://localhost:8080/api/agent/v1` avec `api_key="local"`.

---

## 🐍 Exemple complet en Python

```python
import requests, json

BASE = "http://localhost:8080"
PIN  = ""  # Mets ton PIN ici si activé
HEADERS = {"X-PIN": PIN} if PIN else {}

# 1. Charger le modèle
print("Chargement...")
r = requests.post(f"{BASE}/api/load", json={
    "model": "Qwen_Qwen3-0.6B-Q4_K_M.gguf",
    "threads": 4,
    "context": 4096,
}, headers=HEADERS, timeout=300)
r.raise_for_status()
print("Modèle prêt :", r.json()["model"])

# 2. Poser une question (streaming)
print("\nRéponse : ", end="")
resp = requests.post(f"{BASE}/api/chat",
    json={"messages": [{"role": "user", "content": "Qu'est-ce que llama.cpp ?"}]},
    headers={**HEADERS, "Content-Type": "application/json"},
    stream=True, timeout=(15, 300),
)
for line in resp.iter_lines():
    if not line:
        continue
    text = line.decode()
    if text.startswith("data:"):
        chunk = text[5:].strip()
        if chunk and chunk != "[DONE]":
            obj = json.loads(chunk)
            for choice in obj.get("choices", []):
                print(choice.get("delta", {}).get("content", ""), end="", flush=True)
print()
```
