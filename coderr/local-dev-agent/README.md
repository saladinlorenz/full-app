# local-dev-agent

Assistant de développement local en Python, connecté à un serveur **llama.cpp déjà
installé et déjà lancé** sur votre PC. Aucun code d'installation ou de gestion du
serveur : l'agent est un simple client de l'API compatible OpenAI
(`POST /v1/chat/completions`).

Conçu pour un petit modèle (~2B) : contexte court, résumés automatiques, travail
fichier par fichier, RAG local par mots-clés (SQLite, sans embeddings).

## Installation

```powershell
cd local-dev-agent
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python main.py doctor      # vérifie serveur, chemins, git, adb
python main.py index-docs  # indexe docs/ pour le RAG
```

## Configuration (.env)

```env
LLAMA_BASE_URL=http://127.0.0.1:8080/v1
LLAMA_MODEL=mon-modele-2b
LLAMA_API_KEY=sk-local
WORKSPACE_ROOT=E:\coderr\workspace
DOCS_ROOT=E:\coderr\local-dev-agent\docs
MAX_CONTEXT_TOKENS=4000
MAX_HISTORY_MESSAGES=10
COMMAND_TIMEOUT=30
AUTO_CONFIRM=false
```

## Commandes CLI

```powershell
python main.py chat                 # conversation interactive
python main.py ask "question"       # question ponctuelle
python main.py run "demande"        # mode agent : analyse, plan, exécution, vérification
python main.py plan "demande"       # affiche le plan sans exécuter
python main.py index-docs           # (ré)indexe DOCS_ROOT
python main.py search-docs "adb"    # recherche dans la doc indexée
python main.py files                # arbre du workspace
python main.py config               # configuration active
python main.py doctor               # diagnostic
```

Exemple de mode agent :

```powershell
python main.py run "crée une petite API Flask avec /health, ajoute des tests pytest, initialise git et lance les tests"
```

Cycle : **ANALYSE** (arbre, mémoire, RAG) → **PLAN** (max 8 étapes, confirmation
si `AUTO_CONFIRM=false`) → **EXÉCUTION** (un outil par tour) → **VÉRIFICATION**
(erreurs relues, correctif, tests relancés, résumé final). La mémoire projet est
mise à jour dans `workspace/.agent/memory.md`.

## Commandes dans `chat`

| Commande | Effet |
|---|---|
| `/add <fichier>` | ajoute un fichier au contexte (extraction intelligente) |
| `/context` | état de l'historique et du budget de tokens |
| `/memory` | affiche la mémoire projet |
| `/docs <question>` | recherche dans la doc indexée |
| `/files` | arbre du workspace |
| `/read <chemin>` | lire un fichier |
| `/write <chemin>` | écrire (contenu multi-lignes, `.` seul pour finir) |
| `/create <chemin>` | créer un fichier |
| `/delete <chemin>` | supprimer (confirmation) |
| `/rename <a> <b>` | renommer |
| `/search <texte>` | rechercher dans les fichiers |
| `/shell`, `/cmd`, `/powershell <cmd>` | commandes (confirmation) |
| `/git <cmd>`, `/adb <cmd>` | git / adb (confirmation) |
| `/test` | lance pytest et analyse le résultat |
| `/doctor` | diagnostic |
| `/clear` | vide l'historique |
| `/help`, `/exit` | aide, quitter |

## Format de réponse du modèle

Le prompt système impose un format strict, parsé de façon tolérante
(backticks acceptés, JSON invalide jamais exécuté) :

```
THOUGHT:
courte réflexion

PLAN:
1. étape

ACTION:
{"tool": "write_file", "args": {"path": "app.py", "content": "print('hello')"}}

FINAL:
réponse finale courte
```

Outils disponibles : fichiers (`list_files`, `read_file`, `write_file`,
`create_file`, `append_file`, `delete_file`, `rename_file`, `search_in_files`,
`get_project_tree`), shell (`run_cmd`, `run_powershell`, `run_shell`,
`run_python_file`, `run_pip`), git (`git_status`, `git_init`, `git_add_all`,
`git_commit`, `git_diff`, `git_log`, `run_git`), tests (`run_pytest`,
`run_specific_test`, `parse_test_output`, `list_failing_tests`), adb
(`adb_devices`, `adb_shell`, `adb_push`, `adb_pull`, `adb_install`,
`adb_logcat`, `run_adb`), python (`detect_python_project`,
`detect_requirements`, `create_venv`, `install_requirements`, `run_script`).

## Sécurité

- Toutes les opérations fichiers sont confinées dans `WORKSPACE_ROOT`
  (chemins absolus externes et `..` sortants refusés, suppression du workspace
  racine interdite).
- Commandes destructrices bloquées : `format`, `shutdown`, `diskpart`, `mkfs`,
  `rm -rf /`, `del /s /q C:\`…
- Confirmation requise pour : suppression, shell/cmd/powershell, `git commit`,
  `adb install/push/pull/shell`, `pip install`, création de venv, pytest.
- Avec `AUTO_CONFIRM=true`, chaque action exécutée est quand même affichée.
- Chaque commande a un timeout, capture stdout/stderr, renvoie le code de
  sortie et une sortie tronquée.

## Gestion du contexte (modèle 2B)

- Historique limité à `MAX_HISTORY_MESSAGES` ; au-delà, résumé automatique par
  le modèle, persisté dans `workspace/.agent/memory.md`.
- Budget strict de `MAX_CONTEXT_TOKENS` : les messages les plus anciens sont
  supprimés ou tronqués.
- `/add` n'injecte que les lignes utiles (imports, defs, classes, erreurs).
- RAG : max 3 extraits courts injectés, recherche hybride mots-clés + TF-IDF
  sur des chunks de 800 caractères stockés dans SQLite
  (`workspace/.agent/rag.db`). Les embeddings (sentence-transformers,
  sqlite-vec) sont une option future, désactivée par défaut.

## Tests

```powershell
python -m pytest
```

Couverture : `safe_path` et protection du workspace, lecture/écriture,
recherche dans les fichiers, compression du contexte, parsing des actions du
modèle, exécution de commandes, RAG par mots-clés, détection de projet Python.

## Dépendances

httpx, typer, rich, python-dotenv, pydantic, pytest. Rien d'autre — pas de
LangChain, LlamaIndex, ChromaDB, OpenAI SDK, FastAPI ni base vectorielle.
