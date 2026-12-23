from __future__ import annotations

import re
import subprocess

from agent import ui
from agent.config import get_settings
from agent.tools import files

MAX_OUTPUT_CHARS = 4000

DESTRUCTIVE_PATTERNS = [
    r"\bformat(\.com)?\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bdiskpart\b",
    r"\bmkfs\b",
    r"rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r\s+(/|[a-z]:[\\/])",
    r"del\s+(?:/[sfq]+\s*)+[a-z]:[\\/]",
    r"(rd|rmdir)\s+/s\s+/q\s*[\\/]?\s*[a-z]:[\\/]?",
    r"remove-item\b.*-recurse.*[a-z]:[\\/]\s*$",
    r">\s*/dev/sd[a-z]",
]


def is_destructive(command: str) -> bool:
    return any(re.search(pattern, command, re.IGNORECASE) for pattern in DESTRUCTIVE_PATTERNS)


PUSH_PATTERN = re.compile(r"\bgit\b[^|;&]*\bpush\b", re.IGNORECASE)


def is_git_push(command: str) -> bool:
    """Détecte une poussée vers un remote (git push), quelle que soit la forme."""
    return bool(PUSH_PATTERN.search(command))


def _truncate(output: str) -> str:
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:2000] + "\n... (sortie tronquée) ...\n" + output[-1500:]


def run_command(
    command: str,
    confirm_action: str | None = None,
    timeout: int | None = None,
) -> str:
    """Exécute une commande dans WORKSPACE_ROOT avec timeout et sortie limitée."""
    # Windows n'a pas python3 ; le modèle le demande pourtant souvent.
    command = re.sub(r"^(\s*)python3(?:\.exe)?(?=\s)", r"\1python", command,
                     flags=re.IGNORECASE)
    if is_destructive(command):
        return f"BLOQUÉ : commande destructrice interdite : {command}"
    if is_git_push(command) and get_settings().auto_confirm:
        return (
            "BLOQUÉ : 'git push' vers un remote exige une confirmation explicite ; "
            "AUTO_CONFIRM ne s'applique pas aux push."
        )
    if confirm_action is not None and not ui.confirm(confirm_action):
        return "Commande annulée par l'utilisateur."
    settings = get_settings()
    effective_timeout = timeout or settings.command_timeout
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=str(files.workspace_root()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=effective_timeout,
        )
    except subprocess.TimeoutExpired:
        return f"ERREUR : timeout après {effective_timeout}s : {command}"
    except OSError as error:
        return f"ERREUR : {error}"
    output = result.stdout or ""
    if result.stderr:
        output += f"\n[stderr]\n{result.stderr}"
    return f"[exit {result.returncode}]\n{_truncate(output).strip()}".strip()


def run_shell(command: str) -> str:
    return run_command(command, confirm_action=f"shell : {command}")


def run_cmd(command: str) -> str:
    return run_command(f"cmd /c {command}", confirm_action=f"cmd : {command}")


def run_powershell(command: str) -> str:
    escaped = command.replace('"', '`"')
    return run_command(
        f'powershell -NoProfile -Command "{escaped}"',
        confirm_action=f"powershell : {command}",
    )


def run_python_file(path: str, command: str | None = None) -> str:
    # Certains modèles envoient {"command": "python3 hello5.py"} au lieu de
    # {"path": "hello5.py"}. On accepte les deux formes et on isole le fichier.
    raw = (command or path or "").strip()
    raw = re.sub(r"^(?:python3?|py)(?:\.exe)?\s+", "", raw, flags=re.IGNORECASE)
    if raw:
        raw = raw.split()[0].strip('"\'')
    target = files.safe_path(raw)
    if not target.is_file():
        return f"ERREUR : fichier introuvable : {raw or path}"
    return run_command(f'python "{target}"', confirm_action=f"python : {raw or path}")


def run_pip(command: str) -> str:
    return run_command(
        f"python -m pip {command}",
        confirm_action=f"pip (installation de dépendances) : {command}",
    )
