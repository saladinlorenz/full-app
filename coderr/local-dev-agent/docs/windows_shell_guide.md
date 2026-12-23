# Guide shell Windows (CMD / PowerShell)

L'agent exécute les commandes via `subprocess.run(shell=True)` dans
WORKSPACE_ROOT, donc par défaut via `cmd.exe` sur Windows.

## CMD vs PowerShell

- `/cmd <commande>` : exécute via `cmd /c`. Syntaxe batch classique.
- `/powershell <commande>` : exécute via `powershell -NoProfile -Command`.
- `/shell <commande>` : shell par défaut du système.

## Différences de syntaxe utiles

| Action | CMD | PowerShell |
|---|---|---|
| Lister | `dir` | `Get-ChildItem` / `ls` |
| Variable | `%VAR%` | `$env:VAR` |
| Supprimer | `del fichier` | `Remove-Item fichier` |
| Contenu fichier | `type fichier.txt` | `Get-Content fichier.txt` |
| Enchaîner | `a && b` | `a; b` ou `a; if ($?) { b }` |
| Chercher | `findstr texte fichier` | `Select-String texte fichier` |

## Python et venv

- Activer le venv : `.venv\Scripts\activate` (CMD) ou
  `.venv\Scripts\Activate.ps1` (PowerShell).
- L'agent préfère `python -m pip ...` et `python -m pytest` pour éviter les
  problèmes de PATH.

## Pièges courants

- Les chemins avec espaces doivent être entre guillemets : `"C:\Mon Projet"`.
- `rm -rf` n'existe pas en CMD ; `del /s /q` et `rd /s /q` sont destructeurs
  et bloqués par l'agent.
- Une commande interactive bloque jusqu'au timeout (COMMAND_TIMEOUT, 30 s par
  défaut). Toujours préférer les formes non interactives
  (`git commit -m "..."`, `pip install -q`, `adb logcat -d`).
- Encodage : la console Windows est souvent en cp1252/cp850 ; l'agent lit les
  sorties en UTF-8 avec `errors="replace"`.

## Sécurité de l'agent

Commandes bloquées sans confirmation possible : `format`, `shutdown`,
`diskpart`, `mkfs`, `rm -rf /`, `del /s /q C:\`, `rd /s /q C:\`.
Toutes les autres commandes shell demandent confirmation (sauf AUTO_CONFIRM).
