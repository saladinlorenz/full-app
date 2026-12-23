# -*- coding: utf-8 -*-
"""Discovery — découverte locale de ressources/API/logiciels non intégrés.

Principe de sécurité (mission §10) : ce module **lit** des dossiers et des
fichiers de manifeste, **n'exécute jamais** le code découvert, n'installe rien
et ne lance aucun téléchargement. Il produit :

* des **candidats** persistés dans le world model (``kind=integration_candidate``),
  avec licence, type, dépendances, routes détectées, date de dernière
  modification, drapeaux de risque (scripts d'installation, appels réseau) ;
* un **score de pertinence** déterministe (recouvrement lexical avec le besoin,
  maturité, documentation, routes) ;
* un **brouillon d'adaptateur** (manifeste + squelette de serveur à 4 routes)
  qui n'est écrit sur disque que si l'appelant confirme explicitement.

Toute préparation d'adaptateur écrit uniquement dans ``integrations/<id>/`` et
laisse ``enabled: false`` : l'activation reste une décision humaine.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from gateway.agent import world_model as wm

__all__ = ["DiscoveryEngine"]

ROOT = Path(__file__).resolve().parent.parent.parent
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", ".aider-venv", "venv",
    "dist", "build", ".next", ".cache", ".pytest_cache", "_corbeille",
    "runtime", "shared", "gateway", "portal", "manifests", "smoke",
}
MARKERS = ("package.json", "pyproject.toml", "requirements.txt", "setup.py",
           "server.py", "app.py", "main.py", "index.js", "server.ts", "app.ts")
READ_LIMIT = 120_000
_ROUTE_RE = re.compile(
    r"""(?:@(?:app|router|bp|api)\.(?:get|post|put|delete|patch)\(\s*['"]([^'"]+)['"]"""
    r"""|(?:app|router)\.(?:get|post|put|delete|patch)\(\s*['"]([^'"]+)['"]"""
    r"""|path\(\s*['"]([^'"]+)['"])""")
_NET_RE = re.compile(r"(requests\.|httpx\.|fetch\(|axios\.|urllib\.request|aiohttp)")

KNOWN_IDS = {
    "pc_app", "coderr", "edit_pdf", "youtube", "freellmapi", "chat2api", "postiz",
    "miniverse", "gateway", "embeddings", "rag", "llm", "studio", "portal",
}


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


class DiscoveryEngine:
    """Découvre des logiciels locaux candidats ; ne les exécute jamais."""

    def __init__(self, world: Optional[wm.WorldModel] = None,
                 config: Optional[Dict[str, Any]] = None,
                 roots: Optional[Sequence[Path | str]] = None) -> None:
        self.world = world or wm.WorldModel(config)
        self.config = config or {}
        self.roots = [Path(r) for r in (roots or [ROOT])]

    # ------------------------------------------------------------- découverte
    def _candidate_dirs(self) -> List[Path]:
        found: List[Path] = []
        seen: set[str] = set()
        for root in self.roots:
            if not root.is_dir():
                continue
            for item in sorted(root.iterdir()):
                if not item.is_dir() or item.name in SKIP_DIRS or item.name.startswith("."):
                    continue
                if item.name in KNOWN_IDS:
                    continue
                if self._has_marker(item):
                    key = str(item.resolve()).lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(item)
            # les sous-dossiers d'intégration sont eux-mêmes des apps
            for sub in ("integrations", "app a integrer"):
                integ = root / sub
                if not integ.is_dir():
                    continue
                for item in sorted(integ.iterdir()):
                    if item.is_dir() and item.name not in ("shared",) and self._has_marker(item):
                        key = str(item.resolve()).lower()
                        if key not in seen:
                            seen.add(key)
                            found.append(item)
        return found

    @staticmethod
    def _has_marker(folder: Path) -> bool:
        return any((folder / m).is_file() for m in MARKERS)

    @staticmethod
    def _read(path: Path, limit: int = READ_LIMIT) -> str:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                return handle.read(limit)
        except Exception:  # noqa: BLE001
            return ""

    def inspect(self, folder: Path) -> Dict[str, Any]:
        pkg = folder / "package.json"
        data: Dict[str, Any] = {
            "path": str(folder), "name": folder.name, "type": "inconnu",
            "license": "", "version": "", "deps": 0, "scripts": {},
            "routes": [], "readme": "", "network": False, "risk_flags": [],
            "last_modified": 0.0, "size_mb": 0.0, "markers": [],
        }
        if pkg.is_file():
            try:
                payload = json.loads(self._read(pkg) or "{}")
            except Exception:  # noqa: BLE001
                payload = {}
            data["type"] = "node"
            data["name"] = str(payload.get("name") or folder.name)
            data["license"] = str(payload.get("license") or "")
            data["version"] = str(payload.get("version") or "")
            deps = payload.get("dependencies") or {}
            dev = payload.get("devDependencies") or {}
            data["deps"] = len(deps) + len(dev)
            scripts = payload.get("scripts") or {}
            data["scripts"] = {k: str(v)[:200] for k, v in scripts.items()
                               if k in ("preinstall", "postinstall", "install", "prepare")}
            if data["scripts"]:
                data["risk_flags"].append("scripts_install_executables")
        pyproject = folder / "pyproject.toml"
        if pyproject.is_file():
            text = self._read(pyproject)
            data["type"] = "python"
            m = re.search(r'^name\s*=\s*"([^"]+)"', text, re.M)
            if m:
                data["name"] = m.group(1)
            m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
            if m:
                data["version"] = m.group(1)
            m = re.search(r'^license\s*=\s*"([^"]+)"', text, re.M)
            if m:
                data["license"] = m.group(1)
            data["deps"] = len(re.findall(r'^\s+"?[A-Za-z0-9_.\-]+[<>=~!]', text, re.M))
        req = folder / "requirements.txt"
        if req.is_file() and data["type"] == "inconnu":
            data["type"] = "python"
            data["deps"] = len([l for l in self._read(req).splitlines()
                                if l.strip() and not l.strip().startswith("#")])
        elif req.is_file():
            data["deps"] = max(data["deps"], len([
                l for l in self._read(req).splitlines()
                if l.strip() and not l.strip().startswith("#")]))
        data["markers"] = [m for m in MARKERS if (folder / m).is_file()]
        if data["type"] == "inconnu":
            if any((folder / m).is_file() for m in ("server.py", "app.py", "main.py",
                                                    "setup.py")):
                data["type"] = "python"
            elif any((folder / m).is_file() for m in ("index.js", "server.ts", "app.ts")):
                data["type"] = "node"
        manifest = folder / "manifest.yaml"
        if manifest.is_file():
            text = self._read(manifest, 20_000)
            data["manifest"] = text[:4000]
            m = re.search(r'^name:\s*(.+)$', text, re.M)
            if m:
                data["name"] = m.group(1).strip().strip('"').strip("'")
            m = re.search(r'^license:\s*(.+)$', text, re.M)
            if m and not data["license"]:
                data["license"] = m.group(1).strip().strip('"').strip("'")
            m = re.search(r'^port:\s*(\d+)', text, re.M)
            if m:
                data["declared_port"] = int(m.group(1))
            m = re.search(r'^enabled:\s*(\w+)', text, re.M)
            if m:
                data["declared_enabled"] = m.group(1).lower() in ("true", "yes", "1")
            data["declared_capacities"] = len(re.findall(r'^\s+-\s+name:', text, re.M))
        docs = []
        for name in ("README.md", "README.rst", "README.txt", "readme.md"):
            readme = folder / name
            if readme.is_file():
                docs.append(self._read(readme, 4000))
                break
        data["readme"] = (docs[0] if docs else "")[:1200]
        routes: List[str] = []
        network = False
        total = 0
        files_seen = 0
        for dirpath, dirnames, filenames in os.walk(folder, topdown=True):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for filename in filenames:
                path = Path(dirpath) / filename
                if path.suffix not in (".py", ".js", ".ts", ".mjs", ".tsx"):
                    continue
                files_seen += 1
                if files_seen > 2500:
                    break
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
                text = self._read(path, 60_000)
                for groups in _ROUTE_RE.findall(text):
                    route = next((g for g in groups if g), "") if isinstance(groups, tuple) else groups
                    if route and route not in routes:
                        routes.append(route)
                if _NET_RE.search(text):
                    network = True
                if len(routes) > 80:
                    break
            if files_seen > 2500 or len(routes) > 80:
                break
        data["routes"] = routes[:80]
        data["network"] = network
        data["size_mb"] = round(total / 1e6, 2)
        try:
            data["last_modified"] = max((p.stat().st_mtime for p in folder.rglob("*")
                                         if p.is_file() and p.suffix not in (".pyc",)),
                                        default=folder.stat().st_mtime)
        except Exception:  # noqa: BLE001
            data["last_modified"] = 0.0
        if data["size_mb"] > 200:
            data["risk_flags"].append("taille_importante")
        if network and not data["license"]:
            data["risk_flags"].append("reseau_sans_licence")
        return {k: _json_safe(v) for k, v in data.items()}

    def score(self, candidate: Dict[str, Any], need: str = "") -> Dict[str, Any]:
        """Score déterministe 0 → 1, avec les composantes affichées."""
        routes = len(candidate.get("routes") or [])
        docs = 1.0 if candidate.get("readme") else 0.0
        license_ok = 1.0 if candidate.get("license") else 0.0
        recent = 0.0
        ts = float(candidate.get("last_modified") or 0)
        if ts:
            age_days = max(0.0, (time.time() - ts) / 86400.0)
            recent = max(0.0, 1.0 - age_days / 730.0)
        api = min(1.0, routes / 8.0)
        relevance = 0.0
        if need:
            words = {w for w in re.findall(r"[a-z0-9]{3,}", need.lower())}
            text = (candidate.get("name", "") + " " +
                    candidate.get("readme", "") + " " +
                    " ".join(candidate.get("routes") or [])).lower()
            if words:
                relevance = sum(1 for w in words if w in text) / len(words)
        risks = candidate.get("risk_flags") or []
        penalty = min(0.4, 0.2 * len(risks))
        score = (0.30 * relevance + 0.25 * api + 0.15 * docs + 0.15 * license_ok
                 + 0.10 * recent + 0.05 * (1.0 if candidate.get("type") != "inconnu" else 0))
        score = max(0.0, min(1.0, score - penalty))
        return {"score": round(score, 3),
                "relevance": round(relevance, 3),
                "api": round(api, 3),
                "documented": bool(docs),
                "license": candidate.get("license") or "inconnue",
                "recent": round(recent, 3),
                "risk_flags": risks,
                "penalty": round(penalty, 3)}

    def scan(self, need: str = "") -> Dict[str, Any]:
        t0 = time.time()
        created = 0
        updated = 0
        report_break = False
        candidates_out: List[Dict[str, Any]] = []
        for folder in self._candidate_dirs():
            if time.time() - t0 > 90:
                report_break = True
                break
            try:
                info = self.inspect(folder)
            except Exception as exc:  # noqa: BLE001 — un dossier illisible n'arrête pas le scan
                info = {"path": str(folder), "name": folder.name, "type": "inconnu",
                        "scan_error": f"{type(exc).__name__}: {exc}"}
            scored = self.score(info, need)
            eid = "candidate:" + re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:60]
            res = self.world.upsert(
                kind="integration_candidate", name=info["name"], entity_id=eid,
                summary=(f"{info.get('type')} · licence {scored['license']} · "
                         f"{len(info.get('routes') or [])} route(s) · "
                         f"score {scored['score']}"),
                data={"candidate": info, "score": scored, "need": need[:200],
                      "next_step": "POST /discovery/{id}/prepare (confirmation requise)"},
                provenance="discovery_scan", confidence=scored["score"],
                verification="unverified", status="proposed", checked=True)
            created += 1 if res.get("created") else 0
            updated += 1 if (res.get("changed") and not res.get("created")) else 0
            candidates_out.append({"id": eid, "name": info["name"], **scored,
                                   "type": info.get("type"),
                                   "path": info.get("path")})
        candidates_out.sort(key=lambda c: c.get("score", 0), reverse=True)
        return {"ok": True, "scanned": len(candidates_out),
                "created": created, "updated": updated,
                "seconds": round(time.time() - t0, 2),
                "truncated": bool(report_break),
                "candidates": candidates_out}

    # ------------------------------------------------------------- proposition
    def propose(self, need: str, limit: int = 8) -> Dict[str, Any]:
        """Classe les candidats déjà connus pour un besoin exprimé."""
        if not need.strip():
            raise ValueError("besoin vide : préciser ce qui manque")
        items = self.world.find(kind="integration_candidate", limit=500)
        ranked = []
        for item in items:
            data = item.get("data") or {}
            candidate = data.get("candidate") or {}
            scored = self.score(candidate, need)
            ranked.append({"id": item["id"], "name": item["name"],
                           "path": candidate.get("path", ""),
                           "type": candidate.get("type", ""),
                           "license": scored["license"],
                           "risk_flags": scored["risk_flags"],
                           **scored})
        ranked.sort(key=lambda c: c["score"], reverse=True)
        return {"ok": True, "need": need[:300], "candidates": ranked[:limit],
                "note": "aucun code n'est exécuté ; l'intégration reste une décision humaine"}

    def draft_adapter(self, candidate_id: str) -> Dict[str, Any]:
        item = self.world.entity(candidate_id)
        if not item or item.get("kind") != "integration_candidate":
            raise ValueError(f"candidat inconnu : {candidate_id}")
        data = item.get("data") or {}
        candidate = data.get("candidate") or {}
        name = candidate.get("name") or item["name"]
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "app"
        port = self._suggest_port(slug)
        routes = candidate.get("routes") or []
        base = routes[0] if routes else "/"
        manifest = (
            f"# Brouillon généré par la découverte — NON ACTIVÉ\n"
            f"id: {slug}\nname: {name}\ntype: http\nenabled: false\nport: {port}\n"
            f"description: >\n  Candidat découvert dans {candidate.get('path', '')}.\n"
            f"  Licence: {candidate.get('license') or 'inconnue'}. "
            f"Routes détectées: {len(routes)}.\n"
            f"health:\n  kind: http\n  path: /status\n  timeout_seconds: 5\n"
            f"lifecycle:\n  order: 90\n  wave: 3\n  timeout_s: 20\n"
            f"capacities:\n  - name: {slug}_status\n    method: GET\n    path: /status\n"
            f"  - name: {slug}_create\n    method: POST\n    path: /create\n"
        )
        server = (
            '"""Adaptateur squelette — à relire avant activation.\n\n'
            f"Application candidate : {name}\n"
            f"Dossier source : {candidate.get('path', '')}\n"
            "Aucune dépendance n'est installée par ce fichier.\n"
            '"""\n'
            "from fastapi import FastAPI\nfrom pydantic import BaseModel\n\n"
            "app = FastAPI(title=\"" + name.replace('"', "'") + " adapter\")\n"
            "JOBS: dict = {}\n\n"
            "class CreateBody(BaseModel):\n    message: str = \"\"\n    options: dict = {}\n\n"
            "@app.get(\"/status\")\ndef status():\n"
            f"    return {{\"ok\": True, \"app\": \"{slug}\", \"source\": "
            f"\"{str(candidate.get('path', '')).replace(chr(92), '/')}\", "
            "\"integrated\": False}\n\n"
            "@app.get(\"/health\")\ndef health():\n"
            "    return {\"ok\": True}\n\n"
            "@app.get(\"/jobs\")\ndef jobs():\n    return {\"jobs\": list(JOBS.values())}\n\n"
            "@app.post(\"/create\")\ndef create(body: CreateBody):\n"
            "    return {\"ok\": False, \"error\": \"adaptateur squelette non implémenté\", "
            "\"simulation\": False, \"route_suggere\": \"" + base + "\"}\n"
        )
        return {"ok": True, "id": candidate_id, "slug": slug, "port": port,
                "manifest": manifest, "server": server,
                "writes": [f"integrations/{slug}/manifest.yaml",
                           f"integrations/{slug}/server.py"]}

    def prepare(self, candidate_id: str, confirm: bool = False) -> Dict[str, Any]:
        """Écrit le brouillon d'adaptateur si et seulement si confirm=True."""
        draft = self.draft_adapter(candidate_id)
        if not confirm:
            return {**draft, "written": [], "enabled": False,
                    "note": "confirmation requise : renvoyer {'confirm': true}"}
        slug = draft["slug"]
        folder = ROOT / "integrations" / slug
        folder.mkdir(parents=True, exist_ok=True)
        written = []
        for rel, content in ((folder / "manifest.yaml", draft["manifest"]),
                             (folder / "server.py", draft["server"])):
            rel.write_text(content, encoding="utf-8", newline="\n")
            written.append(str(rel.relative_to(ROOT)).replace("\\", "/"))
        return {**draft, "written": written, "enabled": False,
                "note": "adaptateur écrit ; activation = décision humaine "
                        "(enabled: false, aucune dépendance installée)"}

    def _suggest_port(self, slug: str) -> int:
        used = set()
        declared = (self.config.get("integration_apps") or {})
        for spec in declared.values():
            try:
                used.add(int(spec.get("port")))
            except (TypeError, ValueError):
                pass
        for port in range(3010, 3100):
            if port in used:
                continue
            return port
        return 3999
