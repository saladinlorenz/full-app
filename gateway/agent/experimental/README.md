# Modules expérimentaux (hors chemin critique)

Déplacés ici le 2026-12-04 (bloc 7) après vérification par recherche de code :
**aucune référence** dans `gateway/server.py`, `gateway/agent/*.py` (hors eux-mêmes),
`launcher.py`, les scripts racine ou `portal/index.html`.

| Module | Ancien emplacement | Références mesurées |
|---|---|---|
| `app_manager.py` | `gateway/agent/app_manager.py` | 0 |
| `mode_ombre.py` | `gateway/agent/mode_ombre.py` | 0 |
| `reflexion.py` | `gateway/agent/reflexion.py` | 0 |

Ils ne sont **pas** supprimés : le code reste intact et réactivable. Pour les
remettre en service, les réimporter explicitement depuis
`gateway.agent.experimental.<nom>` (et vérifier les chemins relatifs, voir
`app_manager.BASE_DIR` déjà corrigé).

Rien d'autre n'a été déplacé : les modules listés dans
`module_usage.EXPERIMENTAL` restent à leur place car ils sont importables et
documentés comme désactivés par défaut, pas orphelins.
