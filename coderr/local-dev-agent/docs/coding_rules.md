# Coding rules — local-dev-agent

## Langage et style

- Python 3.10+, code typé partout (`from __future__ import annotations`).
- Modules courts, une responsabilité par fichier.
- Pas d'abstraction inutile : trois lignes similaires valent mieux qu'une
  factory prématurée.
- Messages d'erreur clairs, en français, préfixés par `ERREUR :` quand ils
  sont retournés comme résultat d'outil.

## Dépendances autorisées

httpx, typer, rich, python-dotenv, pydantic, pytest — et la bibliothèque
standard. Interdits : LangChain, LlamaIndex, ChromaDB, OpenAI SDK, FastAPI,
Docker, toute base vectorielle obligatoire.

## Conventions du projet

- Les outils retournent toujours une chaîne de caractères (jamais d'exception
  vers le modèle) ; `execute_tool` attrape tout et renvoie un message clair.
- Toute commande externe passe par `shell.run_command` : timeout, capture
  stdout/stderr, code de sortie, sortie tronquée à MAX_OUTPUT_CHARS.
- Tout chemin fichier passe par `files.safe_path` : confinement strict dans
  WORKSPACE_ROOT, `..` et chemins absolus externes refusés.
- Les confirmations passent par `agent.ui.confirm` (respecte AUTO_CONFIRM).
- Lire la configuration uniquement via `config.get_settings()`.

## Compatibilité Windows

- Toujours `encoding="utf-8", errors="replace"` pour lire du texte.
- Ne jamais supposer `/` comme séparateur : utiliser `pathlib.Path`.
- Les commandes shell tournent via `subprocess.run(shell=True, cwd=workspace)`.
- Ne jamais bloquer : `adb logcat` utilise `-d` (dump), timeout partout.

## Tests

- Chaque test isole WORKSPACE_ROOT via `tmp_path` + `monkeypatch.setenv`
  + `get_settings.cache_clear()`.
- Les tests ne doivent jamais exécuter de commande destructive ni toucher
  au vrai serveur llama.cpp.
