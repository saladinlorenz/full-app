from __future__ import annotations

import difflib
import re
from pathlib import Path

from agent import ui
from agent.config import get_settings

MAX_FILE_CHARS = 50_000
MAX_STR_REPLACE_CHARS = 4000
MAX_DIFF_LINES = 40
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".agent", ".pytest_cache"}


def workspace_root() -> Path:
    return get_settings().workspace_root


def safe_path(path: str | Path) -> Path:
    """Résout un chemin dans WORKSPACE_ROOT ; refuse toute sortie du workspace."""
    root = workspace_root()
    candidate = Path(path)
    target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Accès refusé : '{path}' est hors de WORKSPACE_ROOT")
    return target


def _read_text(target: Path) -> str:
    raw = target.read_bytes()
    if b"\x00" in raw[:1024]:
        raise ValueError(f"'{target.name}' est un fichier binaire, lecture impossible.")
    text = raw.decode("utf-8", errors="replace")
    if len(text) > MAX_FILE_CHARS:
        text = text[:MAX_FILE_CHARS] + f"\n... (tronqué, {len(raw)} octets au total)"
    return text


def list_files(path: str = ".") -> str:
    target = safe_path(path)
    lines: list[str] = []
    for item in sorted(target.rglob("*")):
        if any(part in SKIP_DIRS for part in item.parts):
            continue
        if item.is_file():
            lines.append(str(item.relative_to(target)))
        if len(lines) >= 200:
            lines.append("... (liste tronquée)")
            break
    return "\n".join(lines) or "(dossier vide)"


def get_project_tree(max_depth: int = 3) -> str:
    root = workspace_root()
    lines: list[str] = []

    def walk(directory: Path, depth: int, prefix: str) -> None:
        if depth > max_depth or len(lines) >= 200:
            return
        for item in sorted(directory.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if item.is_dir():
                if item.name in SKIP_DIRS:
                    continue
                lines.append(f"{prefix}{item.name}/")
                walk(item, depth + 1, prefix + "  ")
            else:
                lines.append(f"{prefix}{item.name}")

    walk(root, 1, "")
    return "\n".join(lines) or "(workspace vide)"


def read_file(path: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERREUR : fichier introuvable : {path}"
    try:
        return _read_text(target)
    except ValueError as error:
        return f"ERREUR : {error}"


def _content_argument(content: str | None, old_text: str, new_text: str) -> str | None:
    """Accepte content, ou le couple old_text/new_text envoyé par erreur."""
    if content is not None:
        return content
    if new_text:
        return new_text
    if old_text:
        return old_text
    return None


def write_file(path: str, content: str | None = None,
               old_text: str = "", new_text: str = "") -> str:
    content = _content_argument(content, old_text, new_text)
    if content is None:
        return "ERREUR : contenu manquant pour write_file (content ou new_text)."
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    return f"Fichier écrit : {target.relative_to(workspace_root())} ({len(content)} caractères)"


def create_file(path: str, content: str | None = None,
                old_text: str = "", new_text: str = "") -> str:
    target = safe_path(path)
    if target.exists():
        return f"ERREUR : le fichier existe déjà : {path} (utilise write_file pour l'écraser)"
    return write_file(path, content, old_text, new_text)


def _ws_pattern(old_text: str) -> str:
    """Motif regex tolérant aux espaces de DÉBUT de ligne uniquement.

    Chaque ligne accepte n'importe quelle indentation en tête ; le reste de la
    ligne doit correspondre exactement. Ancré en début de ligne (MULTILINE).
    """
    parts = [r"[ \t]*" + re.escape(line.lstrip(" \t")) for line in old_text.split("\n")]
    return "^" + "\n".join(parts)


def _make_diff(before: list[str], after: list[str]) -> str:
    diff = list(
        difflib.unified_diff(before, after, fromfile="avant", tofile="après", lineterm="", n=2)
    )
    if not diff:
        return ""
    if len(diff) > MAX_DIFF_LINES:
        diff = diff[:MAX_DIFF_LINES] + ["... (diff tronqué)"]
    return "\n".join(diff)


def str_replace(path: str, old_text: str, new_text: str = "") -> str:
    """Remplace une occurrence unique et exacte de old_text par new_text.

    Échoue sans modifier le fichier si old_text est introuvable ou non unique.
    new_text vide supprime l'extrait. Permet une édition partielle : le modèle
    n'a pas à régénérer tout le fichier.

    Robustesse :
    - normalise les fins de ligne (CRLF/LF) pour la correspondance et préserve
      la fin de ligne d'origine à l'écriture ;
    - si la correspondance exacte échoue, retente en ignorant les espaces de
      début de ligne, UNIQUEMENT si le résultat est non ambigu (une seule
      correspondance) ; sinon échoue ;
    - retourne un diff avant/après dans le résultat ;
    - refuse old_text/new_text trop longs pour éviter de régénérer tout un
      fichier via str_replace.
    """
    target = safe_path(path)
    if not target.is_file():
        return f"ERREUR : fichier introuvable : {path}"
    if not old_text:
        return "ERREUR : old_text est vide, rien à remplacer."
    if len(old_text) > MAX_STR_REPLACE_CHARS or len(new_text) > MAX_STR_REPLACE_CHARS:
        return (
            f"ERREUR : old_text/new_text dépasse {MAX_STR_REPLACE_CHARS} caractères. "
            "str_replace sert aux petites modifications ciblées ; utilise write_file "
            "pour réécrire un fichier entier. Fichier non modifié."
        )
    raw = target.read_bytes()
    if b"\x00" in raw[:1024]:
        return f"ERREUR : '{target.name}' est un fichier binaire, édition impossible."
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"ERREUR : '{target.name}' n'est pas du texte UTF-8, édition impossible."

    crlf = "\r\n" in content
    norm = content.replace("\r\n", "\n") if crlf else content
    old_n = old_text.replace("\r\n", "\n")
    new_n = new_text.replace("\r\n", "\n")

    exact = norm.count(old_n)
    note = ""
    if exact == 1:
        updated = norm.replace(old_n, new_n, 1)
    elif exact > 1:
        return (
            f"ERREUR : old_text apparaît {exact} fois dans {path} ; "
            "il doit être unique. Fichier non modifié."
        )
    else:
        matches = list(re.finditer(_ws_pattern(old_n), norm, re.MULTILINE))
        if not matches:
            return f"ERREUR : old_text introuvable dans {path}. Fichier non modifié."
        if len(matches) > 1:
            return (
                f"ERREUR : old_text correspond à {len(matches)} emplacements dans {path} "
                "(même en ignorant l'indentation) ; il doit être unique. Fichier non modifié."
            )
        match = matches[0]
        updated = norm[: match.start()] + new_n + norm[match.end() :]
        note = " (correspondance en ignorant l'indentation)"

    diff = _make_diff(norm.split("\n"), updated.split("\n"))
    out = updated.replace("\n", "\r\n") if crlf else updated
    target.write_text(out, encoding="utf-8", newline="")
    rel = target.relative_to(workspace_root())
    header = f"Remplacement appliqué dans {rel} (1 occurrence){note}."
    return f"{header}\n{diff}" if diff else header


def append_file(path: str, content: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERREUR : fichier introuvable : {path}"
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    return f"Contenu ajouté à : {path}"


def delete_file(path: str) -> str:
    target = safe_path(path)
    if target == workspace_root():
        return "ERREUR : suppression de WORKSPACE_ROOT interdite."
    if not target.is_file():
        return f"ERREUR : fichier introuvable : {path}"
    if not ui.confirm(f"Supprimer {target} ?"):
        return "Suppression annulée."
    target.unlink()
    return f"Fichier supprimé : {path}"


def rename_file(old_path: str, new_path: str) -> str:
    source = safe_path(old_path)
    destination = safe_path(new_path)
    if not source.exists():
        return f"ERREUR : introuvable : {old_path}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    source.rename(destination)
    return f"Renommé : {old_path} -> {new_path}"


def search_in_files(query: str, path: str = ".") -> str:
    target = safe_path(path)
    needle = query.lower()
    matches: list[str] = []
    for item in sorted(target.rglob("*")):
        if any(part in SKIP_DIRS for part in item.parts) or not item.is_file():
            continue
        if item.stat().st_size > MAX_FILE_CHARS:
            continue
        try:
            text = _read_text(item)
        except ValueError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if needle in line.lower():
                matches.append(f"{item.relative_to(target)}:{number}: {line.strip()[:160]}")
                if len(matches) >= 100:
                    matches.append("... (résultats tronqués)")
                    return "\n".join(matches)
    return "\n".join(matches) or f"Aucun résultat pour '{query}'."
