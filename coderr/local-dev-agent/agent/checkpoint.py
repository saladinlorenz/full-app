"""Checkpoints Git : filets de sécurité locaux avant toute modification.

Principe :
- avant chaque modification de fichier ou commande sensible exécutée par
  l'agent, un checkpoint local est créé (commit si l'arbre est sale, sinon
  enregistrement de HEAD) — uniquement si le workspace est déjà un dépôt git,
  pour ne jamais initialiser de dépôt à l'insu de l'utilisateur ;
- `/checkpoint` crée un point de restauration manuel (initialise le dépôt si
  nécessaire) ;
- `/undo` revient au dernier checkpoint (reset --hard, avec confirmation) ;
- `/diff` affiche les modifications depuis le dernier checkpoint.

Tout est strictement LOCAL : ce module ne pousse jamais vers un remote. Les
commits utilisent une identité passée en ligne de commande (`git -c ...`), sans
jamais modifier la configuration git de l'utilisateur.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent import ui
from agent.tools import files

CHECKPOINT_PREFIX = "[checkpoint]"
STATE_FILENAME = "agent_checkpoint"
GIT_TIMEOUT = 30
IDENTITY = ["-c", "user.name=local-dev-agent", "-c", "user.email=agent@local"]

# Outils qui déclenchent un checkpoint automatique avant exécution.
FILE_MUTATIONS = frozenset({
    "write_file", "create_file", "append_file", "str_replace", "rename_file", "delete_file",
})
COMMAND_TOOLS = frozenset({
    "run_cmd", "run_shell", "run_powershell", "run_python_file", "run_pip", "run_script",
    "run_git", "run_adb", "adb_shell", "adb_push", "adb_pull", "adb_install",
})
CHECKPOINT_TOOLS = FILE_MUTATIONS | COMMAND_TOOLS


def _git(args: list[str]) -> tuple[int, str]:
    """Exécute git dans WORKSPACE_ROOT, sans confirmation ni blocage.

    Retourne (code_retour, sortie). Ne lève jamais d'exception.
    """
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(files.workspace_root()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    output = (result.stdout or "").strip()
    if result.stderr and result.stderr.strip():
        output = f"{output}\n{result.stderr.strip()}".strip()
    return result.returncode, output


def is_repo() -> bool:
    code, _ = _git(["rev-parse", "--is-inside-work-tree"])
    return code == 0


def ensure_repo() -> str:
    """Initialise un dépôt git si absent. Retourne un message lisible."""
    if is_repo():
        return "Dépôt git déjà présent."
    code, out = _git(["init"])
    return "Dépôt git initialisé pour les checkpoints." if code == 0 else f"ERREUR : git init a échoué : {out}"


def _state_path() -> Path:
    """Chemin du fichier d'état, rangé DANS le .git : jamais suivi, ne salit
    donc jamais l'arbre de travail (préserve la coalescence des checkpoints)."""
    code, git_dir = _git(["rev-parse", "--absolute-git-dir"])
    if code == 0 and git_dir.strip():
        return Path(git_dir.strip()) / STATE_FILENAME
    return files.workspace_root() / ".git" / STATE_FILENAME


def _record(commit: str) -> None:
    state = _state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(commit.strip(), encoding="utf-8")


def last_checkpoint() -> str | None:
    """Hash du dernier checkpoint enregistré, ou None si absent/invalide."""
    state = _state_path()
    if not state.is_file():
        return None
    commit = state.read_text(encoding="utf-8").strip()
    if not commit:
        return None
    code, _ = _git(["cat-file", "-e", f"{commit}^{{commit}}"])
    return commit if code == 0 else None


def create_checkpoint(reason: str = "checkpoint manuel", *, init_if_needed: bool = False) -> str:
    """Crée un point de restauration local.

    Coalescence : si l'arbre de travail est propre, HEAD est déjà un point de
    restauration valable — on l'enregistre sans créer de commit. Sinon on commit
    l'état courant avec un message clair `[checkpoint] <reason>`.
    """
    if not is_repo():
        if not init_if_needed:
            return "Aucun dépôt git dans le workspace : lance /checkpoint pour en initialiser un."
        message = ensure_repo()
        if message.startswith("ERREUR"):
            return message

    code, status = _git(["status", "--porcelain"])
    if code == 0 and not status.strip():
        head_code, head = _git(["rev-parse", "HEAD"])
        if head_code == 0:
            _record(head)
            return f"Checkpoint (arbre propre) : {head[:8]} — {reason}"

    # Le workspace coderr peut être un sous-dossier d'un dépôt plus large :
    # ne jamais committer les modifications situées hors du workspace.
    _git(["add", "-A", "--", "."])
    # Le workspace coderr est ignoré par le .gitignore du dépôt parent :
    # aucun fichier n'est alors indexé. Ne pas lancer un commit vide avec
    # pathspec, qui échouerait sur "pathspec . did not match".
    if _git(["diff", "--cached", "--quiet"])[0] == 0:
        return f"Checkpoint ignoré : aucun fichier suivi modifié ({reason})."
    commit_args = [*IDENTITY, "commit", "-m", f"{CHECKPOINT_PREFIX} {reason}"]
    # Dans un depot encore vide, git commit -- . echoue avec
    # "pathspec . did not match any file(s) known to git". L index ne
    # contient deja que le workspace (add -- .), donc on omet le pathspec.
    if _git(["rev-parse", "HEAD"])[0] == 0:
        commit_args += ["--", "."]
    code, out = _git(commit_args)
    if code != 0:
        lowered = out.lower()
        if "nothing to commit" in lowered or "rien à commiter" in lowered:
            head_code, head = _git(["rev-parse", "HEAD"])
            if head_code == 0:
                _record(head)
                return f"Checkpoint (aucun changement) : {head[:8]}"
            return "Checkpoint ignoré : dépôt vide (aucun contenu à commiter)."
        return f"ERREUR : commit du checkpoint échoué : {out}"
    head_code, head = _git(["rev-parse", "HEAD"])
    if head_code == 0:
        _record(head)
        return f"Checkpoint créé : {head[:8]} — {reason}"
    return f"Checkpoint créé — {reason}"


def before_change(reason: str) -> str:
    """Checkpoint automatique avant une modification.

    Non bloquant : ne fait rien si le workspace n'est pas un dépôt git (n'initialise
    jamais de dépôt automatiquement). Retourne un court statut (vide si inactif).
    """
    if not is_repo():
        return ""
    return create_checkpoint(reason)


def undo() -> str:
    """Revient au dernier checkpoint (reset --hard), avec confirmation explicite."""
    if not is_repo():
        return "ERREUR : aucun dépôt git dans le workspace."
    commit = last_checkpoint()
    if commit is None:
        return "ERREUR : aucun checkpoint enregistré. Crée-en un avec /checkpoint."
    if not ui.confirm(
        f"Revenir au checkpoint {commit[:8]} ? Les modifications postérieures non "
        "checkpointées seront perdues."
    ):
        return "Annulé : aucun retour effectué."
    code, out = _git(["reset", "--hard", commit])
    if code != 0:
        return f"ERREUR : retour au checkpoint impossible : {out}"
    _git(["clean", "-fd"])
    return f"Retour au checkpoint {commit[:8]} effectué."


def diff_since_checkpoint() -> str:
    """Affiche les modifications du workspace depuis le dernier checkpoint."""
    if not is_repo():
        return "ERREUR : aucun dépôt git dans le workspace."
    commit = last_checkpoint()
    if commit is None:
        return "Aucun checkpoint enregistré ; utilise d'abord /checkpoint."
    _, stat = _git(["diff", "--stat", commit])
    _, body = _git(["diff", commit])
    if not body.strip() and not stat.strip():
        return f"Aucune modification depuis le checkpoint {commit[:8]}."
    header = f"Modifications depuis le checkpoint {commit[:8]} :"
    parts = [header]
    if stat.strip():
        parts.append(stat.strip())
    if body.strip():
        parts.append(body.strip())
    return "\n\n".join(parts)
