# Project brief — local-dev-agent

## Quoi

Un assistant de développement local en Python, connecté à un serveur llama.cpp
déjà lancé (`http://127.0.0.1:8080/v1`, API compatible OpenAI).

Le serveur llama.cpp ne fait PAS partie de ce projet : il est installé, démarré
et géré en dehors. L'agent est un simple client HTTP.

## Pourquoi

- Travailler entièrement en local, sans cloud ni API payante.
- Utiliser un petit modèle (~2B) : l'outil doit être économe en contexte.
- Automatiser les tâches courantes : créer des fichiers, lancer des tests,
  exécuter git, adb, pip, corriger des erreurs à partir des logs.

## Principes de conception

1. Le modèle ne reçoit jamais tout le projet : seulement la mémoire compressée,
   l'arbre du workspace, les fichiers pertinents, les erreurs récentes et
   3 extraits RAG maximum.
2. Historique limité à MAX_HISTORY_MESSAGES ; au-delà, résumé automatique
   persisté dans `workspace/.agent/memory.md`.
3. Chaque action dangereuse (suppression, shell, git, adb, pip) demande
   confirmation, sauf AUTO_CONFIRM=true — et l'action est toujours affichée.
4. Toutes les opérations fichiers sont confinées dans WORKSPACE_ROOT.
5. Format de réponse strict (THOUGHT / PLAN / ACTION / FINAL) avec parser
   tolérant : un JSON invalide n'est jamais exécuté.

## Cycle du mode agent (`run`)

ANALYSE → PLAN (max 8 étapes, confirmation) → EXÉCUTION (outil par outil)
→ VÉRIFICATION (lecture des erreurs, correctif, relance des tests, résumé).

## Hors périmètre (v1)

- Embeddings / base vectorielle (l'option sentence-transformers + sqlite-vec
  est prévue mais désactivée par défaut).
- Interface web, streaming, multi-projets.
- Toute gestion du serveur llama.cpp.
