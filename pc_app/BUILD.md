# Build Local Chat (Windows)

## Prerequis

- Windows 10/11 64 bits.
- Python 3.12 (3.10 ou plus accepte) avec pip, et un acces reseau pour installer PyInstaller.
- PowerShell 5.1.
- Les sources : `server.py`, `storage.py`, `system_info.py`, `static/`, `localchat.spec`, `build_exe.ps1`.

## Build

Depuis `E:\pc_app`, dans PowerShell :

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

Le script verifie Python, installe ou met a jour PyInstaller, puis execute :

```powershell
python -m PyInstaller --clean --noconfirm localchat.spec
```

Resultat : `dist\LocalChat\LocalChat.exe` (application one-folder, console).

## Donnees externes (non incluses dans l'exe)

`config.json`, les modeles, le moteur llama.cpp, l'espace de travail et la base
SQLite restent hors de l'executable. Disposition cible autour de l'exe :

```text
dist\LocalChat\
  LocalChat.exe
  config.json
  models_gguf\      (fichiers .gguf)
  llama_bin\        (llama-server.exe et ses DLL)
  workspace\
  data\             (localchat.db, cree au besoin)
  .aider-venv\      (optionnel, agent Aider)
```

`config.json` est optionnel : sans lui, les valeurs par defaut sont utilisees.
Les chemins `models_dir`, `bin_dir` et `workspace_dir` peuvent etre absolus ou
relatifs au dossier de base de l'application.

## Mode frozen

`server.py` et `storage.py` distinguent les fichiers embarques des donnees
externes :

- `STATIC` utilise `sys._MEIPASS` pour servir `static/` depuis `_internal/`.
- `APP_HOME` utilise le dossier de `LocalChat.exe` pour `config.json`,
  `workspace/`, `models_gguf/`, `llama_bin/`, `data/` et `.aider-venv/`.

La disposition decrite ci-dessus fonctionne donc directement autour de
`dist\LocalChat\LocalChat.exe`, sans deplacer les donnees dans `_internal/`.
