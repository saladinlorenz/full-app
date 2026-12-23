# -*- coding: utf-8 -*-
"""Cycle de vie logiciel : specification -> code agent -> inspection -> livraison."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

CODERR_WORKSPACE = Path("coderr/local-dev-agent/workspace")
SHARED_PROJECTS = Path("shared/projects")
IGNORE = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build"}


def _slug(text: str, limit: int = 48) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (base[:limit].strip("-") or "projet")


def _tree(root: Path, limit: int = 300) -> list[Path]:
    out: list[Path] = []
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if any(part in IGNORE for part in p.parts):
            continue
        if p.is_file():
            out.append(p)
        if len(out) >= limit:
            break
    return out


def _copy_project(src: Path, dest: Path) -> list[str]:
    copied: list[str] = []
    for path in _tree(src):
        rel = path.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(str(target))
    return copied


class SoftwareDirector:
    def __init__(self, executor: Callable[[str, dict], Awaitable[Any]]) -> None:
        self.executor = executor

    async def run(self, objective: str, *, name: str = "", language: str = "fr",
                  timeout: float = 1200.0, acceptance: Optional[list[str]] = None) -> dict:
        objective = str(objective or "").strip()
        if not objective:
            return {"ok": False, "error": "objectif obligatoire"}
        project = _slug(name or objective)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe = f"{project}-{stamp}"
        coderr_dir = CODERR_WORKSPACE / safe
        shared_dir = SHARED_PROJECTS / safe
        coderr_dir.mkdir(parents=True, exist_ok=True)
        shared_dir.mkdir(parents=True, exist_ok=True)
        criteria = [str(x) for x in (acceptance or []) if str(x).strip()]
        spec = (
            f"# Specification - {project}\n\n"
            f"## Objectif\n{objective}\n\n"
            "## Criteres d acceptation\n"
            + ("\n".join(f"- {c}" for c in criteria) if criteria else
               "- application fonctionnelle, code lisible, README avec commande de lancement")
            + "\n\n## Contraintes\n"
            "- travailler dans le dossier indique ; ne pas modifier les autres projets\n"
            "- livrer un README avec installation, lancement et tests\n"
            "- lancer les tests disponibles et rapporter leur resultat reel\n"
            "- ne jamais inventer un resultat de test\n"
        )
        (coderr_dir / "SPEC.md").write_text(spec, encoding="utf-8")
        (shared_dir / "SPEC.md").write_text(spec, encoding="utf-8")
        request = (
            f"Construis l application dans le dossier absolu {coderr_dir.resolve()}.\n"
            f"Objectif : {objective}\n"
            f"Langue de documentation : {language}.\n"
            "Travaille uniquement dans ce dossier. Pour une application web statique, "
            "cree des fichiers SEPARES et COURTS (moins de 70 lignes chacun) : "
            "index.html pour la structure, styles.css pour le style, app.js pour la "
            "logique. N inclus ni CSS ni JavaScript dans index.html. Cree aussi un "
            "README avec les commandes exactes de lancement. Ne cree pas de fichier "
            "de dependances inutile. Ecris un seul fichier par action, puis termine "
            "par un resume des fichiers crees."
        )
        started = time.time()
        output = ""
        for attempt in range(2):
            try:
                result = await asyncio.wait_for(
                    self.executor("code_agent", {"request": request, "timeout": timeout}),
                    timeout=timeout + 60)
                output = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            except Exception as exc:
                output = f"Erreur: {type(exc).__name__}: {exc}"
            busy = bool(re.search(r"(?i)(\b409\b|generation est en cours|generation en cours)",
                                  output))
            if not busy or attempt == 1:
                break
            await asyncio.sleep(20)
        files = _tree(coderr_dir)
        copied = _copy_project(coderr_dir, shared_dir)
        log = (
            f"# Journal de construction\n\nObjectif : {objective}\n\n"
            f"Dossier coderr : {coderr_dir.resolve()}\n\n"
            f"Sortie de l agent :\n\n{output[:20000]}\n"
        )
        (shared_dir / "BUILD_LOG.md").write_text(log, encoding="utf-8")
        (shared_dir / "FILES.json").write_text(
            json.dumps([str(p.relative_to(shared_dir)) for p in _tree(shared_dir)],
                       ensure_ascii=False, indent=2), encoding="utf-8")
        code_files = [p for p in files if p.suffix.lower() in
                      (".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".go", ".rs",
                       ".java", ".cs", ".sh", ".ps1", ".sql")]
        readme = [p for p in files if p.name.lower().startswith("readme")]
        test_evidence = bool(re.search(
            r"(?i)(\b[0-9]+ passed\b|tests? (ok|passed|reussis)|pytest.*passed|"
            r"all tests passed|0 failed)", output))
        failure = output.strip().lower().startswith(("erreur", "error", "failed"))
        status = "blocked" if (failure and not code_files) else (
            "verified" if test_evidence and code_files else "delivered")
        if not code_files:
            status = "blocked"
        manifest = {
            "ok": status != "blocked", "status": status, "objective": objective,
            "project": safe, "coderr_dir": str(coderr_dir.resolve()),
            "shared_dir": str(shared_dir.resolve()), "files": copied,
            "code_files": [str(p.relative_to(coderr_dir)) for p in code_files],
            "readme": [str(p.relative_to(coderr_dir)) for p in readme],
            "test_evidence": test_evidence, "agent_output": output[:12000],
            "duration": round(time.time() - started, 1),
            "warning": ("" if test_evidence else "aucune preuve de test explicite dans la sortie"),
        }
        (shared_dir / "MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest["manifest"] = str(shared_dir / "MANIFEST.json")
        return manifest