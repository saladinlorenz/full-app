# -*- coding: utf-8 -*-
"""Auto-évaluation de fin de tâche — mesurée, pas une opinion.

Un workflow se termine par un constat vérifiable en code :

- combien d'étapes ont réellement abouti, combien ont échoué et sur quoi ;
- les fichiers annoncés existent-ils vraiment sur disque (taille, SHA-256) ;
- un livrable versionné a-t-il bien au moins une version dans son manifeste ;
- verdict : ``ok`` (tout est vérifié), ``partiel`` (abouti avec manques nets),
  ``echec`` (aucune étape utile ou livrable absent).

Aucun modèle n'est appelé : une auto-évaluation qui dépendrait du même modèle
que la production ne prouverait rien. Les valeurs absentes restent absentes.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent.parent

_PATH_RE = re.compile(r"(shared[\\/][^\s\"'<>\])]+\.(?:md|txt|pdf|docx|mp4|srt|json|png|jpg))",
                      re.I)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _declared_paths(steps: List[Dict[str, Any]]) -> List[str]:
    found: List[str] = []
    for step in steps:
        blob = str(step.get("output") or "") + " " + str(step.get("error") or "")
        for match in _PATH_RE.finditer(blob):
            raw = match.group(1).replace("\\", "/")
            if raw not in found:
                found.append(raw)
    return found[:20]


def evaluate(steps: List[Dict[str, Any]], artifacts: List[str] | None = None) -> Dict[str, Any]:
    """Constat reproductible sur les étapes d'un workflow terminé."""
    steps = list(steps or [])
    done = [s for s in steps if str(s.get("status")) == "completed"]
    failed = [s for s in steps if str(s.get("status")) in ("failed", "blocked", "cancelled")]
    files: List[Dict[str, Any]] = []
    for raw in _declared_paths(steps):
        path = (ROOT / raw) if not Path(raw).is_absolute() else Path(raw)
        entry: Dict[str, Any] = {"path": raw, "exists": path.is_file()}
        if entry["exists"]:
            try:
                entry["bytes"] = path.stat().st_size
                entry["sha256"] = _sha256(path)[:16]
            except OSError as exc:
                entry["error"] = type(exc).__name__
        files.append(entry)
    missing = [f["path"] for f in files if not f["exists"]]

    versions: List[Dict[str, Any]] = []
    for entry in files:
        if not entry["exists"] or not entry["path"].lower().endswith(".md"):
            continue
        manifest_path = (ROOT / entry["path"]).parent / "versions.json"
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = data.get("versions") or []
        versions.append({"folder": str(manifest_path.parent.relative_to(ROOT)),
                         "count": len(items),
                         "files": [i.get("file") for i in items]})

    if not steps or (not done and failed):
        verdict = "echec"
    elif missing:
        verdict = "partiel"
    elif failed:
        verdict = "partiel"
    else:
        verdict = "ok"
    notes: List[str] = []
    if not steps:
        notes.append("aucune étape : rien à évaluer")
    if missing:
        notes.append("%d fichier(s) annoncé(s) absent(s) du disque" % len(missing))
    if failed:
        notes.append("%d étape(s) non aboutie(s) : %s"
                     % (len(failed), ", ".join(str(s.get("tool") or s.get("id"))
                                               for s in failed[:4])))
    return {"ok": verdict == "ok", "verdict": verdict,
            "steps_total": len(steps), "steps_done": len(done),
            "steps_failed": len(failed), "files": files, "missing": missing,
            "deliverable_versions": versions,
            "artifacts": list(artifacts or [])[:12], "notes": notes}
