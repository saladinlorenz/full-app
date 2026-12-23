# 🏁 Benchmark Coding — Gemma3 vs Gemma4 (Local Chat API)

> **Date** : 29/10/2026 · **Contexte** : 8192 tokens · **Threads** : auto · **Flash Attention** : ON · **Vision** : désactivée

---

## 📊 Résumé

| Modèle | Taille | Chargement | TTFT moy | Vitesse | Fiabilité |
|--------|--------|:----------:|:--------:|:-------:|:---------:|
| **gemma-3-1b** ⭐ | 769 Mo | 56.6s | **2.54s** | **4.5 m/s** | 6/6 |
| gemma-4-E2B | 2 963 Mo | 10.7s | 3.02s | 2.5 m/s | 6/6 |
| gemma-3n-E2B | 2 659 Mo | 70.5s | 3.54s | 2.1 m/s | 6/6 |

### Vitesse génération (mots/s)
```
gemma-3-1b    ████████████████████  4.5
gemma-4-E2B   ███████████░░░░░░░░░  2.5
gemma-3n-E2B  █████████░░░░░░░░░░░  2.1
```

---

## 🔬 Résultats détaillés

### gemma-3-1b (769 Mo) — ⭐ RECOMMANDÉ

| Prompt | TTFT | Vitesse | Durée |
|--------|:----:|:-------:|:-----:|
| Hello Python | 2.05s | 3.8 m/s | 5.8s |
| FizzBuzz | 2.08s | 6.6 m/s | 16.5s |
| Async HTTP client | 2.18s | 5.6 m/s | 20.0s |
| SQL query builder | 2.16s | 5.3 m/s | 54.5s |
| Debug / bug fix | 3.65s | 2.9 m/s | 8.9s |
| Refactor | 3.15s | 2.9 m/s | 6.3s |
| **Moyenne** | **2.54s** | **4.5 m/s** | — |

---

### gemma-3n-E2B (2 659 Mo)

| Prompt | TTFT | Vitesse | Durée |
|--------|:----:|:-------:|:-----:|
| Hello Python | 2.72s | 2.0 m/s | 11.0s |
| FizzBuzz | 2.79s | 2.4 m/s | 21.7s |
| Async HTTP client | 3.07s | 2.7 m/s | 43.9s |
| SQL query builder | 2.93s | 1.7 m/s | 66.7s |
| Debug / bug fix | 5.26s | 1.7 m/s | 18.1s |
| Refactor | 4.45s | 2.1 m/s | 8.2s |
| **Moyenne** | **3.54s** | **2.1 m/s** | — |

---

### gemma-4-E2B (2 963 Mo)

| Prompt | TTFT | Vitesse | Durée |
|--------|:----:|:-------:|:-----:|
| Hello Python | 2.88s | 1.8 m/s | 7.2s |
| FizzBuzz | 2.19s | 3.1 m/s | 20.7s |
| Async HTTP client | 2.60s | 3.0 m/s | 87.7s |
| SQL query builder | 2.38s | 2.7 m/s | 147.2s |
| Debug / bug fix | 4.33s | 2.0 m/s | 15.7s |
| Refactor | 3.72s | 2.5 m/s | 6.9s |
| **Moyenne** | **3.02s** | **2.5 m/s** | — |

> [!NOTE]
> Gemma-4 produit des réponses **beaucoup plus longues** (147s sur SQL builder vs 54s pour 3-1b). Il est plus verbeux/détaillé mais plus lent en débit brut.

---

## 🎯 Analyse pour OpenCode

### Pourquoi `gemma-3-1b` gagne pour OpenCode ?

OpenCode envoie des requêtes fréquentes et courtes (complétion de code, explication de fonction, fix rapide). Ce qui compte :

| Critère | gemma-3-1b | gemma-4-E2B | gemma-3n-E2B |
|---------|:----------:|:-----------:|:------------:|
| TTFT (réactivité) | ✅ 2.54s | ⚠️ 3.02s | ❌ 3.54s |
| Débit (tok/s) | ✅ 4.5 | ⚠️ 2.5 | ❌ 2.1 |
| RAM utilisée | ✅ 769 Mo | ❌ 2 963 Mo | ❌ 2 659 Mo |
| Fiabilité 6/6 | ✅ | ✅ | ✅ |
| Chargement | ⚠️ 57s | ✅ **11s** | ❌ 71s |

> [!TIP]
> **Gemma-4-E2B** peut être intéressant si tu veux des réponses plus complètes/détaillées sur du code complexe, et que tu charges le modèle une seule fois au démarrage (10.7s seulement !).

---

## ⚙️ Configuration OpenCode

### Charger le modèle au démarrage
```bash
curl -X POST http://localhost:8080/api/load \
  -H "Content-Type: application/json" \
  -d '{
    "model": "google_gemma-3-1b-it-Q4_K_M.gguf",
    "threads": 4,
    "context": 8192,
    "flash_attn": true,
    "disable_thinking": true
  }'
```

### Config OpenCode (`~/.config/opencode/config.json` ou similaire)
```json
{
  "providers": {
    "localchat": {
      "name": "Local Chat",
      "base_url": "http://localhost:8080/api/agent/v1",
      "api_key": "local",
      "model": "local"
    }
  }
}
```

### Ou en variables d'environnement
```bash
OPENAI_BASE_URL=http://localhost:8080/api/agent/v1
OPENAI_API_KEY=local
OPENAI_MODEL=local
```

### Test rapide
```bash
curl -X POST http://localhost:8080/api/agent/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer local" \
  -d '{
    "model": "local",
    "messages": [{"role": "user", "content": "Write a Python hello world"}],
    "stream": false,
    "temperature": 0.1,
    "max_tokens": 256
  }'
```

---

## 💡 Recommandation finale

| Cas d'usage | Modèle recommandé |
|-------------|:-----------------:|
| **OpenCode (usage quotidien)** | `gemma-3-1b` — plus rapide, léger |
| **Code complexe / architecture** | `gemma-4-E2B` — plus détaillé, charge vite |
| **gemma-3n-E2B** | ❌ Le moins bon des deux mondes |

> [!IMPORTANT]
> Le serveur Local Chat doit être **démarré et le modèle chargé avant d'ouvrir OpenCode**. Lance `start.bat` puis charge le modèle via l'interface ou l'API `/api/load`.
