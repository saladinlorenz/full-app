# HANDOFF.md — reprise de session

> Dernière mise à jour : 2026-12-04, blocs 1→8 terminés sur la branche
> `feat/consolidation-client-loop`. Chaque statut vient du code lu et d'un
> appel réel, pas d'un import supposé.

## Où en est le travail

| Bloc | État | Ce qui le prouve |
|---|---|---|
| 1 — fiabilité de base | **fait, commité** | superviseur borné, `/services` 0,05 s, `paths_check`, UTF-8 ; `f264697` |
| 2 — banc + autorité unique | **fait, commité** | S1–S10 par code, `STATE.md` §4 ablation, `llm_stats` ; `9b3a198`, `ca18fe8` |
| 3 — routage + livrables | **fait, commité** | présélection 20/20, plan 20/20, `evaluation.py`, `deliverables.py` ; `b8a7f12` |
| 4 — obstacles + fabrique | **fait, commité** | casebook, venv isolé, OpenAPI, compétences, manuels ; `b8a7f12` |
| 5 — navigation web | **fait, commité** | `browse_extract` déterministe, 12 outils, clic sous approbation ; `659ba2a` |
| 6 — boucle client | **fait, commité** | RSS/CSV/page, CRM, preuves SHA-256, qualité FR/EN/AR ; `e3af7fe` |
| 7 — nettoyage prudent | **fait** | base obsolète archivée, 1 241 `__pycache__` supprimés, 3 orphelins déplacés ; redémarrage complet 12/12 + scénarios réels |
| 8 — documentation d'état | **fait** | ce fichier + `STATE.md` mis à jour depuis le code |

## Statut par composant (IMPORTABLE / EXÉCUTABLE / VÉRIFIÉ)

| Composant | Statut | Preuve réelle |
|---|---|---|
| Registre unique `/tools` | **VÉRIFIÉ** | 292 outils, un seul dispatch `_execute_tool_impl` |
| `tool_index.py` (FTS5 + embeddings) | **VÉRIFIÉ** | 292/292 vecteurs, self-check 3/3 FR/EN/AR, `/routing/replay` 20/20 |
| `planner.py` | **VÉRIFIÉ** | plan 20/20 ; S6 clarification ; question de définition → réponse directe |
| `chef.py` / `workflow.py` | **VÉRIFIÉ** | S1 et S7 exécutés par le banc ; état persistant `gateway/jobs.db` |
| `deliverables.py` / `evaluation.py` | **VÉRIFIÉ** | S10 : `v1.md` → `v2.md` + `versions.json` ; verdict sans LLM |
| `obstacles.py` / casebook | **VÉRIFIÉ** | self-check 6/6 erreurs classées, casebook aller-retour |
| `tool_factory.py` | **VÉRIFIÉ** | outil Python exécuté dans `runtime/agent_sandbox_venv` ; route OpenAPI appelée |
| `skills_tools.py` | **VÉRIFIÉ** | self-check : succès 2 → 3 sur une compétence réelle |
| `browse.py` (extraction) | **VÉRIFIÉ** | titre/table/lien/formulaire/schéma, injection signalée, S9 10,8 s |
| `browse_task` (navigateur) | **VÉRIFIÉ** | page réelle lue ; clic sans jeton → `requires_approval` ; hôte interne bloqué |
| `client_loop.py` / `client_tools.py` | **VÉRIFIÉ** | self-check : 2 nouveaux puis 2 doublons, CRM, preuve SHA-256, qualité FR/EN/AR |
| `revenue.py` / `blog.py` / `video_pro_tools.py` | **VÉRIFIÉ** | `runtime/proofs/revenue_proof.json` 17/17 ; `video_pro_proof.json` 10/10 ; blog **non configuré** |
| HARNESS navigateur/bureau/système | **VÉRIFIÉ** | `HARNESS_PHASE3_STATUS.md`, `HARNESS_PHASE4_STATUS.md` |
| `supervisor.py` / `service_probes.py` | **VÉRIFIÉ** | a relancé des services réels ; `/services` non bloquant |
| `brain.py` | **EXÉCUTABLE** | routes `/brain/*` legacy, hors chemin `/chef` |
| Modules expérimentaux | **IMPORTABLE** | `module_usage.EXPERIMENTAL` désactivés par défaut ; 3 orphelins dans `gateway/agent/experimental/` |
| Intégrations `integrations/*` | **NON ACTIVES** | squelettes `simulation:true`, `enabled: false` |

## Banc avant / après

| Mesure | Avant | Après | Source |
|---|---|---|---|
| Présélection d'outils | 15/20 | **20/20** | `/routing/replay` |
| Plan complet | 11/20 | **20/20** | `/routing/replay` |
| S9 — 10 sites → tableau | ~33,6 s (navigateur) | **10,8 s** (déterministe) | `runtime/bench/last.json` |
| Banc complet | 8/10 puis S3 KO | **9/10** (S4 seul bloqué) | `runtime/bench/last.json` |
| S3 — vidéo pro verticale | KO (nom d'export) | **OK 231,0 s**, MP4 vérifié | banc `bloc6-complet` |
| Redémarrage complet | services partiels | **12/12 sains + superviseur** | `python launcher.py status` |

Détail du banc final : S1 26,8 s ; S2 12,6 s ; S3 231,0 s ; S4 bloqué ;
S5 1,9 s ; S6 1,1 s ; S7 65,5 s ; S8 0,0 s ; S9 10,8 s ; S10 6,8 s.
Total 356,9 s, 0 appel LLM sur les scénarios testés.
Vérification post-nettoyage : S6 1,5 s, S9 12,4 s, S10 10,4 s → 3/3 OK.

## Ce qui a été retiré / déplacé (bloc 7)

- Archivé : `runtime/rag_index_old_20261128.db` (15 441 920 octets) →
  `runtime/archive/db-2026-12-04/` avec `MANIFEST.json` et SHA-256
  `fbee0981…`. Aucune référence dans le code.
- Supprimé : 1 241 dossiers `__pycache__` (0 juste après, 28 recréés à
  l'import lors du redémarrage — comportement normal de Python), `runtime/smoke`,
  `coderr/local-dev-agent/.pytest-tmp`, `.pytest_cache`.
- Déplacé sans suppression : `app_manager.py`, `mode_ombre.py`, `reflexion.py`
  → `gateway/agent/experimental/` (0 référence mesurée). Voir son `README.md`.
- Aucune base active, aucun service, aucun modèle `.gguf` touché.

## Blocages et limites honnêtes

- **S4** exige `BLOG_PROVIDER` + `BLOG_*` (WordPress/Ghost/webhook) : sans cela
  le self-check et le banc rapportent `bloqué`, jamais un faux succès.
- L'isolation du System Engine HARNESS reste « répertoire + environnement +
  quotas », **pas** une sandbox noyau.
- Le signal sémantique des embeddings est faible sur des descriptions courtes
  (cosinus 0,15–0,51) : le lexical + synonymes portent la présélection.
- `browse_extract` ne rend pas les pages JavaScript et ne contourne pas les
  anti-bots ; `browse_task` n'exécute que des étapes explicites.
- La boucle client ne fait aucun envoi : pas de messagerie, pas de facturation,
  pas de fusion de doublons CRM.
- `module_usage` ne voit pas `acos`/`planner` (points d'entrée non instrumentés).
- Les intégrations tierces restent des squelettes désactivés.
- Freesound (grant `client_credentials`) et Google Geocoding (API à activer)
  restent des actions humaines.

## Reprise immédiate

```powershell
cd 'E:\my full app'
python launcher.py status                  # 12/12 sains + superviseur attendus
python launcher.py restart --only gateway  # après un changement gateway
Invoke-RestMethod http://127.0.0.1:8000/selfcheck/status | ConvertTo-Json -Depth 5
# Banc réel (rapide) :
python -c "import urllib.request,json; r=urllib.request.Request('http://127.0.0.1:8000/bench/run', data=json.dumps({'ids':['S6','S9','S10'],'wait':True}).encode(), headers={'Content-Type':'application/json'}); print(json.load(urllib.request.urlopen(r, timeout=1800))['summary'])"
```

Points de vigilance inchangés : `.gateway.lock` peut bloquer un redémarrage
(terminer le PID vivant sans écoute) ; `runtime/desired.json` définit l'état
désiré du superviseur ; `_corbeille/` et `_sauvegardes/` sont ignorés par git ;
aucun secret n'est renvoyé par `/setup/status` ni `/tools/run`.
