from __future__ import annotations

from agent.tools import files, shell


def detect_python_project() -> str:
    root = files.workspace_root()
    found: list[str] = []
    if (root / "pyproject.toml").is_file():
        found.append("pyproject.toml")
    if (root / "requirements.txt").is_file():
        found.append("requirements.txt")
    if (root / "setup.py").is_file():
        found.append("setup.py")
    if (root / ".venv").is_dir():
        found.append(".venv (environnement virtuel)")
    py_files = [p for p in root.glob("*.py")]
    if py_files:
        found.append(f"{len(py_files)} fichier(s) .py à la racine")
    if not found:
        return "Aucun projet Python détecté dans le workspace."
    return "Projet Python détecté : " + ", ".join(found)


def detect_requirements() -> str:
    root = files.workspace_root()
    requirements = root / "requirements.txt"
    if requirements.is_file():
        return requirements.read_text(encoding="utf-8", errors="replace").strip() or "(fichier vide)"
    return "(aucun requirements.txt)"


def create_venv() -> str:
    if (files.workspace_root() / ".venv").is_dir():
        return "Le venv .venv existe déjà."
    return shell.run_command(
        "python -m venv .venv",
        confirm_action="créer un venv (.venv)",
        timeout=120,
    )


def install_requirements() -> str:
    if not (files.workspace_root() / "requirements.txt").is_file():
        return "ERREUR : pas de requirements.txt dans le workspace."
    return shell.run_command(
        "python -m pip install -r requirements.txt",
        confirm_action="pip install -r requirements.txt (installation de dépendances)",
        timeout=300,
    )


def run_script(path: str) -> str:
    return shell.run_python_file(path)
