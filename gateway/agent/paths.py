# -*- coding: utf-8 -*-
"""Chemins sûrs, fondés sur une racine configurée (jamais le dossier courant).

Règle unique : tout outil qui écrit un fichier passe par ``safe_path()``. La
racine est ``AGENT_ROOT`` si définie, sinon la racine du dépôt déduite du
fichier (``gateway/agent/paths.py`` → parents[2]). Un chemin relatif est résolu
sous cette racine ; un chemin absolu n'est accepté que s'il reste **dans** la
racine. Toute tentative de sortie (``..``, lecteur différent, chemin absolu
externe) lève ``PathEscape``.

Aucune supposition sur le dossier courant : un lancement depuis un autre
répertoire ne peut plus écrire dans un dossier voisin (incident `my full_app`).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Union


class PathEscape(ValueError):
    """Chemin refusé car hors de la racine autorisée."""


def root() -> Path:
    """Racine de travail autorisée (configurable, jamais le CWD seul)."""
    value = os.getenv("AGENT_ROOT", "").strip()
    if value:
        return Path(value).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def safe_path(path: Union[str, Path], *, base: Optional[Union[str, Path]] = None,
              must_exist: bool = False, create_parents: bool = False,
              allow_absolute_inside: bool = True) -> Path:
    """Résout ``path`` sous ``base`` (ou la racine) et refuse toute évasion.

    - relatif : joint à la base puis résolu ;
    - absolu : accepté seulement s'il est déjà dans la base ;
    - ``must_exist`` : lève ``FileNotFoundError`` si absent ;
    - ``create_parents`` : crée le dossier parent (jamais le fichier).
    """
    base_path = Path(base).expanduser().resolve() if base else root()
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("chemin vide")
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        if not allow_absolute_inside:
            raise PathEscape(f"chemin absolu refusé : {raw}")
        resolved = candidate.resolve()
    else:
        resolved = (base_path / candidate).resolve()
    try:
        resolved.relative_to(base_path)
    except ValueError:
        raise PathEscape(
            f"chemin hors racine refusé : {raw} (racine {base_path})") from None
    if must_exist and not resolved.exists():
        raise FileNotFoundError(str(resolved))
    if create_parents:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def safe_relative(path: Union[str, Path], *, base: Optional[Union[str, Path]] = None) -> str:
    """Comme ``safe_path`` mais renvoie le chemin relatif à la base (POSIX)."""
    base_path = Path(base).expanduser().resolve() if base else root()
    return safe_path(path, base=base_path).relative_to(base_path).as_posix()


def is_inside(path: Union[str, Path], *, base: Optional[Union[str, Path]] = None) -> bool:
    """Vrai si ``path`` reste dans la base (sans lever)."""
    try:
        safe_path(path, base=base)
        return True
    except (PathEscape, ValueError):
        return False
