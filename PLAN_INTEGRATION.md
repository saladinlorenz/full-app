# PLAN_INTEGRATION — greffes allin1-agent → full app (2026-11-23)

Principe : **local = celui qui ne dort jamais, le plus utilisé** ; les API gratuites
sont des **booster** (secours + tâches fortes). Debian/téléphone/MMClaw/dashboard
allin1 exclus.

- [x] A. freellmapi :8001 → `freellmapi/` (port 3001) + coffre data/ hors git + local épinglé priorité 1 + start_all
- [x] B. rôles planner/summarizer via freellm `auto` ; executor local ; fallback engine
- [x] C. `gateway/agent/json_guard.py` (schéma strict + retry correctif + rotation) + tests serveur factice
- [x] D. Postiz `postiz/` port 8002 + connecteur gateway (risque write_reversible, publication = accord requis) + outils social_*
- [x] E. outil `freellm_status` (santé plateformes, cooldowns, quotas consommés)
- [ ] F. docs (CONNEXIONS, AGENT_ARCHITECTURE, PROGRESS) + régression complète + commits

Interdit pendant ce chantier : charger/redémarrer le serveur llama.cpp (:8900) —
l'utilisateur a besoin de son PC. Tests d'inférence réelle = reports.
