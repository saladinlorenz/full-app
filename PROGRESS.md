# PROGRESS

État au 2026-11-29 — court, factuel, preuves dans `QUEUE.md`.

- 12 services sains (gateway, RAG, LLM local, pc_app, coderr, PDF, studio,
  Postiz, FreeLLMAPI, Chat2API, Miniverse, embeddings).
- 155 capacités prêtes, 3 dégradées (Google Maps), 0 clé manquante.
- Embeddings locaux : 384 dims, cache SQLite, 2,353 s à froid / 0,004 s à chaud.
- 19 manifestes d'apps, 12 activés, 0 erreur.
- Auto-contrôles réels : 4/4 OK (`gateway/selfcheck.db`).
- Routage corrigé : définition directe, actualité fraîche -> web_search,
  création de fichier -> `code_write_file`.
- Nettoyage : 30 scripts jetables + 3 artefacts en quarantaine avec SHA-256.
- Prochain : B.3 assistant de configuration, puis self-model C.

Bloqué côté humain : grant Freesound, activation Google Geocoding.
