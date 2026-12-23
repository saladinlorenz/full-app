# -*- coding: utf-8 -*-
"""Livrables versionnés sur disque (documents markdown).

Un livrable n'existe que si le fichier existe. Ce module écrit réellement
``shared/documents/<horodatage>-<slug>/v1.md``, puis ``v2.md``, ``v3.md``… lors
d'une révision, avec un manifeste ``versions.json`` (empreinte SHA-256, taille,
instruction, date). Aucune version n'écrase la précédente.

Toute écriture passe par :func:`gateway.agent.paths.safe_path` : un chemin
absolu hors dépôt ou un ``..`` est refusé.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway.agent.paths import PathEscape, root, safe_path

BASE_REL = "shared/documents"


def _base() -> Path:
    return root() / "shared" / "documents"


def slugify(text: str, maxlen: int = 44) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    value = value[:maxlen].strip("-")
    return value or "document"


def new_folder(title: str) -> Path:
    """Crée un dossier de livrable horodaté et le renvoie (chemin absolu)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = _base() / f"{stamp}-{slugify(title)}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(folder: Path) -> Dict[str, Any]:
    path = folder / "versions.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {"folder": folder.relative_to(root()).as_posix(), "versions": []}


def _save_manifest(folder: Path, data: Dict[str, Any]) -> None:
    (folder / "versions.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def write_version(folder: Path, text: str, *, instruction: str = "",
                  language: str = "fr",
                  extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Écrit la prochaine version (v1, v2, …) et met à jour le manifeste."""
    folder = Path(folder).resolve()
    base = _base().resolve()
    if folder != base and base not in folder.parents:
        raise PathEscape(f"dossier de livrable hors de {BASE_REL} : {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(folder)
    number = len(manifest.get("versions") or []) + 1
    path = folder / f"v{number}.md"
    if path.exists():  # sécurité : on n'écrase jamais une version existante
        number += 1
        path = folder / f"v{number}.md"
    path.write_text(text, encoding="utf-8")
    entry = {
        "version": number,
        "file": path.relative_to(root()).as_posix(),
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
        "chars": len(text),
        "language": language,
        "instruction": instruction,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    manifest.setdefault("versions", []).append(entry)
    if extra:
        manifest.update(extra)
    _save_manifest(folder, manifest)
    return {"ok": True, "path": path, "relative": entry["file"],
            "version": number, "sha256": entry["sha256"], "manifest": manifest}


def latest_text(folder: Path) -> str:
    manifest = _manifest(Path(folder))
    versions = manifest.get("versions") or []
    if not versions:
        raise FileNotFoundError("aucune version dans " + str(folder))
    return (root() / versions[-1]["file"]).read_text(encoding="utf-8")


def read_source(path: str, *, base: Optional[str] = None) -> Dict[str, Any]:
    """Lit un livrable existant, en refusant tout chemin hors dépôt."""
    resolved = safe_path(path, base=base, must_exist=True)
    if resolved.suffix.lower() not in (".md", ".txt"):
        raise ValueError("seuls .md et .txt sont révisables : " + str(resolved))
    text = resolved.read_text(encoding="utf-8")
    return {"path": resolved, "folder": resolved.parent, "text": text}


def list_versions(folder: Path) -> List[Dict[str, Any]]:
    return list(_manifest(Path(folder)).get("versions") or [])
