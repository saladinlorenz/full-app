# Intégrer les 4 comptes Chat2API avec quotas journaliers

## État actuel

Votre Chat2API (port 8082) compte **4 comptes** connectés :
1. **DeepSeek** - AI assistant (modèle : deepseek-v4-flash)
2. **Perplexity** - AI search assistant (modèle : perplexity)
3. **Qwen AI** - International (modèle : qwen)
4. **Kimi** - AI assistant (modèle : kimi)

Configuration actuelle :
- Stratégie : `failover` (utilise le premier disponible, puis bascule si échec)
- Modèle par défaut : `deepseek-v4-flash`
- Base URL : `http://127.0.0.1:8082/v1`
- Clé env : `CHAT2API_LOCAL_KEY`

## Problème

La stratégie `failover` n'utilise qu'**un seul compte à la fois** (dans l'ordre de priorité). Pour utiliser les 4 comptes de façon équitable avec des quotas, il faut changer de stratégie.

## Solution : Rotation round-robin avec quotas

### 1. Modifier `config.yaml`

Ajouter ou modifier la section chat2api pour ajouter :

```yaml
chat2api:
  enabled: true
  install_dir: E:/apps/Chat2API
  cmd: ['E:/apps/Chat2API/node_modules/electron/dist/electron.exe', '.']
  base_url: http://127.0.0.1:8082/v1
  management_url: http://127.0.0.1:8082/v0/management
  strategy: round-robin  # CHANGEZ de "failover" à "round-robin"
  model: deepseek-v4-flash  # Modèle par défaut (optionnel)
  api_key_env: CHAT2API_LOCAL_KEY
  # NOUVEAU : Configuration de rotation et quotas
  rotation:
    mode: "round-robin"  # ou "balanced" ou "weighted"
    daily_quotas:
      deepseek: 15      # 15 requêtes par jour maximum
      perplexity: 10     # 10 requêtes par jour maximum
      qwen: 12           # 12 requêtes par jour maximum
      kimi: 8            # 8 requêtes par jour maximum
  # Fin nouvelle section
```

### 2. Clés API dans le vault

Les 4 clés sont déjà dans votre vault :
- `chat2api-local-key` : valeur locale dans le coffre vault (jamais versionnée) (DeepSeek)
- `chat2api-management` : `ee89bfc60aeae228f40b458a16ffbd93ea9e6831` (gestion globale)

Vérifiez que chaque compte a sa clé spécifique. Dans Chat2API dashboard, chaque compte a sa propre clé utilisateur.

### 3. Utilisation quotidienne

Le système va maintenant :
1. **Faire le tour** des 4 comptes en ordre rotatif
2. **Respecter les quotas** journaliers configurés
3. **Recharger** au lendemain à minuit (heure système)
4. **Basculer** gracieusement si un quota est atteint

### 4. Exemple d'usage

Chaque requête au LLM va :
1. Tourner vers le compte suivant dans la liste
2. Décrementer le compteur de ce quota
3. Si quota atteint → passer au compte suivant
4. Réinitialiser tous les compteurs le lendemain

### 5. Personnalisation des quotas

Voici des suggestions de quotas raisonnables selon l'usage :

| Compte | Usage suggéré | Quota quotidien |
|--------|--------------|----------------|
| DeepSeek | Raisonnement complexe, pensée | 15 |
| Perplexity | Recherche web, informations | 10 |
| Qwen | Traitement long, texte | 12 |
| Kimi | Texte très long, documents | 8 |

**Total quotidien** : 45 requêtes partagées entre 4 IA différentes.

### 6. Monitoring

Vous pouvez suivre l'usage via :
- Le dashboard Chat2API (onglet "Accounts" / "Usage")
- Les logs du système (`runtime/logs/chat2api.log`)
- La commande `python runtime/store_c2a.py` pour voir les usages actuels

### 7. Redémarrage après modification

Après avoir modifié `config.yaml` :
```bash
# Redémarrer chat2api pour prendre en compte la nouvelle stratégie
# (ou utiliser l'interface dashboard pour recharger la config)
```

## Note importante

Le système actuel détecte 4 comptes "Online" et "Enabled" dans Chat2API. La stratégie `round-robin` sera préférable à `failover` pour votre cas d'usage. Assurez-vous que chaque compte dans Chat2API a :
- Un statut "Online"
- Des modèles disponibles
- Une clé API valide

---

**Pour appliquer ces changements :**
1. Éditez `E:\my full app\config.yaml`
2. Ajoutez/Modifiez la section `chat2api` comme ci-dessus
3. Redémarrez Chat2API
4. Le système commencera la rotation avec quotas dès la prochaine requête