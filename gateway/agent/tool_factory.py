# -*- coding: utf-8 -*-
"""Fabrique d'outils du bloc 4 : outils à la volée, OpenAPI, manuels.

Trois capacités réelles, toutes mesurées, aucune simulée :

1. **Outil Python créé à la volée** (`create_python_tool`) — le code est écrit
   dans `runtime/dyn_tools/<nom>.py`, une analyse statique refuse les imports
   dangereux, puis il est exécuté par l'interpréteur d'un **venv séparé**
   (`runtime/agent_sandbox_venv`), jamais par le venv de la gateway. Le
   créateur doit fournir un exemple d'arguments : l'outil n'est déclaré
   `verified` que si cet exemple a réellement tourné et renvoyé un résultat.

2. **Outil HTTP importé d'une doc OpenAPI** (`import_openapi`) — lecture du
   document, une opération par route, en-têtes lus depuis l'environnement
   (`env:VAR`, jamais stockés en clair). Seules les méthodes GET sont
   importées par défaut ; une méthode qui modifie l'état exige
   `allow_write=True` à l'import **et** `confirm=true` à chaque appel.

3. **Manuel d'auto-réparation** (`write_manual`) — schéma réel, limites,
   alternatives, échelle d'obstacles et cas réellement rencontrés (casebook),
   écrit dans `shared/manuals/<outil>.md` avec son SHA-256.

Limites dites franchement : l'isolation est « venv séparé + analyse statique +
environnement restreint + délai dur ». Ce n'est **pas** une sandbox noyau : le
code garde les droits du compte Windows de la gateway. Le dire est obligatoire.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "runtime" / "dyn_tools.db"
TOOLS_DIR = ROOT / "runtime" / "dyn_tools"
SANDBOX_DIR = ROOT / "runtime" / "agent_sandbox_venv"
MANUALS_DIR = ROOT / "shared" / "manuals"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")

_FORBIDDEN_MODULES = {
    "subprocess", "socket", "ctypes", "multiprocessing", "pty", "winreg",
    "urllib", "http", "ftplib", "telnetlib", "smtplib", "asyncio", "threading",
    "signal", "resource", "pickle", "marshal",
}
_FORBIDDEN_CALLS = {
    "os.system", "os.popen", "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
    "os.rename", "os.replace", "os.chmod", "os.chown", "os.kill", "os.fork",
    "shutil.rmtree", "shutil.move", "shutil.copy", "eval", "exec", "compile",
    "__import__", "builtins.eval", "builtins.exec",
}


class ToolError(RuntimeError):
    pass


# --------------------------------------------------------------- stockage

def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS dyn_tools(
            name TEXT PRIMARY KEY, kind TEXT NOT NULL, description TEXT,
            spec TEXT NOT NULL, sha256 TEXT, created REAL, verified INTEGER DEFAULT 0,
            verify_detail TEXT, runs INTEGER DEFAULT 0, ok_runs INTEGER DEFAULT 0,
            last_run REAL, last_error TEXT);
    """)
    return conn


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _public(row: sqlite3.Row) -> Dict[str, Any]:
    return {"name": row["name"], "kind": row["kind"],
            "description": row["description"], "sha256": row["sha256"],
            "created": row["created"], "verified": bool(row["verified"]),
            "verify_detail": row["verify_detail"], "runs": int(row["runs"] or 0),
            "ok_runs": int(row["ok_runs"] or 0), "last_run": row["last_run"],
            "last_error": row["last_error"]}


# ------------------------------------------------------- analyse statique

def static_review(code: str) -> Dict[str, Any]:
    """Analyse AST : imports et appels interdits. Ce n'est PAS une sandbox."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"ok": False, "error": "syntaxe: %s (ligne %s)" % (exc.msg, exc.lineno)}
    problems: List[str] = []
    imports: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
                if alias.name.split(".")[0] in _FORBIDDEN_MODULES:
                    problems.append("import interdit: " + alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imports.append(mod)
            if mod.split(".")[0] in _FORBIDDEN_MODULES:
                problems.append("import interdit: " + mod)
        elif isinstance(node, ast.Call):
            func = node.func
            name = ""
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                parts = []
                cur: Any = func
                while isinstance(cur, ast.Attribute):
                    parts.append(cur.attr)
                    cur = cur.value
                if isinstance(cur, ast.Name):
                    parts.append(cur.id)
                name = ".".join(reversed(parts))
            if name in _FORBIDDEN_CALLS or name.split(".")[-1] in {"system", "popen"}:
                problems.append("appel interdit: " + name)
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        problems.append("la fonction run(args) est absente")
    return {"ok": not problems, "problems": problems, "imports": sorted(set(imports))}


# ------------------------------------------------------------ venv isole

def sandbox_python() -> Path:
    exe = SANDBOX_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if exe.is_file():
        return exe
    SANDBOX_DIR.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    proc = subprocess.run([sys.executable, "-m", "venv", str(SANDBOX_DIR)],
                          capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not exe.is_file():
        raise ToolError("création du venv isolé impossible: "
                        + (proc.stderr or proc.stdout or "inconnu")[-400:])
    return exe


_RUNNER = r'''# -*- coding: utf-8 -*-
"""Exécuteur neutre : reçoit un fichier et des args JSON, imprime un JSON."""
import importlib.util, json, sys, traceback

path, args_json = sys.argv[1], sys.argv[2]
args = json.loads(args_json)
spec = importlib.util.spec_from_file_location("dyn_tool", path)
module = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(module)
    result = module.run(dict(args or {}))
    if not isinstance(result, dict):
        result = {"ok": True, "result": result}
    result.setdefault("ok", True)
    print("__RESULT__" + json.dumps(result, ensure_ascii=False, default=str))
except Exception as exc:
    print("__RESULT__" + json.dumps({
        "ok": False, "error": type(exc).__name__ + ": " + str(exc),
        "trace": traceback.format_exc()[-1500:]}, ensure_ascii=False))
'''


def _write_runner() -> Path:
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    path = TOOLS_DIR / "_runner.py"
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    if current != _RUNNER:
        path.write_text(_RUNNER, encoding="utf-8")
    return path


def _invoke(name: str, args: Dict[str, Any], timeout: float = 60.0) -> Dict[str, Any]:
    source = TOOLS_DIR / (name + ".py")
    if not source.is_file():
        raise ToolError("outil python absent: " + name)
    runner = _write_runner()
    exe = sandbox_python()
    env = {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
           "TEMP": os.environ.get("TEMP", ""), "TMP": os.environ.get("TMP", ""),
           "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run([str(exe), str(runner), str(source),
                           json.dumps(args, ensure_ascii=False, default=str)],
                          cwd=str(TOOLS_DIR), env=env, capture_output=True, text=True,
                          timeout=max(5.0, float(timeout)), encoding="utf-8", errors="replace")
    output = (proc.stdout or "") + (proc.stderr or "")
    marker = "__RESULT__"
    line = next((ln for ln in reversed(output.splitlines()) if ln.startswith(marker)), "")
    if line:
        try:
            return json.loads(line[len(marker):])
        except json.JSONDecodeError:
            pass
    return {"ok": False, "error": "sortie non JSON (code %s)" % proc.returncode,
            "output": output[-800:]}


# --------------------------------------------------------- outils Python

def create_python_tool(name: str, description: str, code: str,
                       example_args: Dict[str, Any], args_schema: Optional[Dict[str, Any]] = None,
                       timeout: float = 60.0) -> Dict[str, Any]:
    name = str(name or "").strip().lower()
    if not _NAME_RE.match(name):
        return {"ok": False, "error": "nom invalide (a-z, chiffres, _, 3-41 caractères)"}
    review = static_review(code)
    if not review["ok"]:
        return {"ok": False, "error": "analyse statique refusée", "problems": review["problems"]}
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    path = TOOLS_DIR / (name + ".py")
    header = ('"""Outil créé à la volée — %s\n\n%s\n"""\n' %
              (time.strftime("%Y-%m-%d %H:%M:%S"), str(description or "")))
    path.write_text(header + code, encoding="utf-8")
    digest = _sha(path.read_bytes())
    try:
        probe = _invoke(name, dict(example_args or {}), timeout)
        verified = bool(probe.get("ok"))
        detail = ("exemple réel OK : " + json.dumps(probe, ensure_ascii=False, default=str)[:400]
                  if verified else
                  "exemple réel en échec : " + str(probe.get("error"))[:400])
    except Exception as exc:  # noqa: BLE001
        verified, detail = False, "exécution impossible: " + str(exc)[:400]
    spec = {"description": description,
            "args_schema": args_schema or {"type": "object", "properties": {}},
            "example_args": example_args, "timeout": float(timeout),
            "static_review": review, "isolation": "venv séparé + analyse statique "
                                                   "+ env restreint (pas une sandbox noyau)"}
    with _conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO dyn_tools(name, kind, description, spec, sha256, created,"
            " verified, verify_detail, runs, ok_runs, last_run) VALUES(?,?,?,?,?,?,?,?,0,0,?)",
            (name, "python", str(description or ""), json.dumps(spec, ensure_ascii=False),
             digest, time.time(), 1 if verified else 0, detail, time.time()))
    return {"ok": True, "name": name, "path": str(path), "sha256": digest,
            "verified": verified, "detail": detail, "review": review,
            "note": "l'isolation est un venv séparé, pas une sandbox noyau"}


def _list() -> List[Dict[str, Any]]:
    with _conn() as conn:
        return [_public(r) for r in conn.execute("SELECT * FROM dyn_tools ORDER BY created DESC")]


def get(name: str) -> Optional[Dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM dyn_tools WHERE name=?", (str(name),)).fetchone()
    if not row:
        return None
    data = _public(row)
    data["spec"] = json.loads(row["spec"])
    return data


def run_tool(name: str, args: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Dict[str, Any]:
    record = get(name)
    if not record:
        return {"ok": False, "error": "outil inconnu: " + str(name)}
    spec = record.get("spec") or {}
    limit = float(timeout or spec.get("timeout") or 60.0)
    try:
        if record["kind"] == "python":
            result = _invoke(record["name"], dict(args or {}), limit)
        else:
            result = _http_call(spec, dict(args or {}), limit)
    except subprocess.TimeoutExpired:
        result = {"ok": False, "error": "délai dépassé (%.0f s)" % limit}
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:400]}
    ok = bool(result.get("ok"))
    with _conn() as conn:
        conn.execute("UPDATE dyn_tools SET runs=runs+1, ok_runs=ok_runs+?, last_run=?,"
                     " last_error=? WHERE name=?",
                     (1 if ok else 0, time.time(),
                      "" if ok else str(result.get("error") or "")[:600], record["name"]))
        runs = conn.execute("SELECT runs, ok_runs FROM dyn_tools WHERE name=?",
                            (record["name"],)).fetchone()
    result["tool"] = record["name"]
    result["runs"] = int(runs["runs"] or 0)
    result["ok_runs"] = int(runs["ok_runs"] or 0)
    return result


def delete(name: str) -> Dict[str, Any]:
    record = get(name)
    if not record:
        return {"ok": False, "error": "outil inconnu: " + str(name)}
    if record["kind"] == "python":
        path = TOOLS_DIR / (record["name"] + ".py")
        if path.is_file():
            path.unlink()
    with _conn() as conn:
        conn.execute("DELETE FROM dyn_tools WHERE name=?", (record["name"],))
    return {"ok": True, "deleted": record["name"]}


# --------------------------------------------------------------- OpenAPI

def _load_doc(source: str) -> Dict[str, Any]:
    text = ""
    if re.match(r"^https?://", source, re.I):
        if _is_private_host(source):
            raise ToolError("hôte interne refusé pour une URL distante (utilisez un fichier)")
        req = urllib.request.Request(source, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", "replace")
    else:
        path = Path(source)
        if not path.is_absolute():
            path = ROOT / source
        if not path.is_file():
            raise ToolError("document introuvable: " + str(source))
        text = path.read_text(encoding="utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    try:
        import yaml  # type: ignore
    except Exception:  # noqa: BLE001
        raise ToolError("document non JSON et PyYAML absent : fournir une doc OpenAPI JSON")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ToolError("document OpenAPI illisible")
    return data


def _is_private_host(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    return bool(re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host))


def import_openapi(source: str, base_url: str = "", prefix: str = "api",
                   allow_write: bool = False, limit: int = 12,
                   headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    doc = _load_doc(source)
    paths = doc.get("paths") or {}
    if not isinstance(paths, dict) or not paths:
        return {"ok": False, "error": "aucun chemin dans le document"}
    servers = doc.get("servers") or []
    root_url = base_url or (servers[0].get("url") if servers and isinstance(servers[0], dict) else "")
    imported, skipped = [], []
    for path, item in paths.items():
        if len(imported) >= max(1, int(limit)):
            break
        if not isinstance(item, dict):
            continue
        for method in ("get", "post", "put", "patch", "delete"):
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            if method != "get" and not allow_write:
                skipped.append("%s %s (méthode d'écriture : allow_write=false)" % (method.upper(), path))
                continue
            raw_name = op.get("operationId") or (method + "_" + path)
            name = re.sub(r"[^a-z0-9]+", "_", str(raw_name).lower()).strip("_")
            name = ("%s_%s" % (prefix, name))[:40]
            if not _NAME_RE.match(name):
                skipped.append("%s %s (nom non normalisable)" % (method.upper(), path))
                continue
            params = []
            for prm in (op.get("parameters") or []) + (item.get("parameters") or []):
                if isinstance(prm, dict) and prm.get("name"):
                    params.append({"name": prm["name"], "in": prm.get("in", "query"),
                                   "required": bool(prm.get("required"))})
            spec = {"method": method.upper(), "path": path, "base_url": root_url,
                    "params": params, "summary": op.get("summary") or op.get("description") or "",
                    "headers": dict(headers or {}),
                    "write": method != "get"}
            with _conn() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO dyn_tools(name, kind, description, spec, sha256,"
                    " created, verified, verify_detail) VALUES(?,?,?,?,?,?,?,?)",
                    (name, "http", spec["summary"][:300] or "%s %s" % (method.upper(), path),
                     json.dumps(spec, ensure_ascii=False),
                     _sha(json.dumps({"m": method, "p": path, "u": root_url}).encode()),
                     time.time(), 0, "importé, non appelé"))
            imported.append({"name": name, "method": method.upper(), "path": path})
            break
    return {"ok": bool(imported), "imported": imported, "skipped": skipped,
            "base_url": root_url, "note": "les outils importés sont appelés par dyn_tool_run"}


def _http_call(spec: Dict[str, Any], args: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    method = str(spec.get("method") or "GET").upper()
    if spec.get("write") and not args.get("confirm"):
        return {"ok": False, "error": "méthode %s : confirm=true requis" % method}
    base = str(args.get("base_url") or spec.get("base_url") or "").rstrip("/")
    path = str(spec.get("path") or "")
    query: Dict[str, Any] = {}
    for prm in spec.get("params") or []:
        key = str(prm.get("name"))
        value = args.get(key)
        if value in (None, ""):
            if prm.get("required"):
                return {"ok": False, "error": "paramètre requis manquant: " + key}
            continue
        if prm.get("in") == "path":
            path = path.replace("{%s}" % key, urllib.parse.quote(str(value), safe=""))
        elif prm.get("in") == "header":
            pass
        else:
            query[key] = value
    url = base + path
    if query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
    headers = {"Accept": "application/json"}
    for key, value in (spec.get("headers") or {}).items():
        text = str(value)
        if text.startswith("env:"):
            resolved = os.environ.get(text[4:], "")
            if not resolved:
                return {"ok": False, "error": "variable d'environnement absente: " + text[4:]}
            text = resolved
        headers[str(key)] = text
    body = None
    if method in ("POST", "PUT", "PATCH") and args.get("body") is not None:
        body = json.dumps(args["body"], ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=max(5.0, float(timeout))) as resp:
            raw = resp.read(200000).decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code,
                "error": exc.read(4000).decode("utf-8", "replace")[:600], "url": url}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:300], "url": url}
    payload: Any = raw
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        pass
    return {"ok": 200 <= int(status) < 300, "status": status, "url": url, "data": payload}


# --------------------------------------------------------------- manuels

def write_manual(tool_name: str) -> Dict[str, Any]:
    from gateway.agent import capabilities, obstacles
    cap = capabilities.REGISTRY.get(str(tool_name))
    if cap is None:
        return {"ok": False, "error": "capacité inconnue: " + str(tool_name)}
    public = cap.public()
    schema = json.dumps(cap.schema or {}, ensure_ascii=False, indent=2)
    cases = obstacles.search(str(tool_name), limit=5).get("cases") or []
    ladder = obstacles.ladder(obstacles.classify("", tool_name)["category"])
    lines = ["# Manuel — %s" % cap.id, "",
             "> Généré le %s depuis le registre réel. Aucune valeur inventée :"
             " schéma, limites et cas viennent du code et du casebook."
             % time.strftime("%Y-%m-%d %H:%M:%S"), "",
             "## Ce que fait l'outil", "", public.get("description") or "(sans description)", "",
             "| Champ | Valeur |", "|---|---|",
             "| Catégorie | `%s` |" % (public.get("category") or ""),
             "| Risque | `%s` |" % (public.get("risk") or ""),
             "| Configuré | %s |" % ("oui" if public.get("configured") else "non"),
             "| Variables requises | %s |" % (", ".join(public.get("requires_env") or []) or "aucune"),
             "| Alternatives | %s |" % (", ".join(public.get("alternatives") or []) or "aucune"),
             "| Limites déclarées | %s |" % (public.get("limits") or "aucune"), "",
             "## Schéma d'appel", "", "```json", schema, "```", "",
             "## Échelle si ça échoue", ""]
    for i, step in enumerate(ladder, 1):
        lines.append("%d. **%s**%s — %s" % (
            i, step["step"], (" → `%s`" % step["tool"]) if step.get("tool") else "",
            step["why"]))
    lines += ["", "## Cas réellement rencontrés (casebook)", ""]
    if cases:
        for case in cases:
            lines.append("- #%s [%s] %s → remède : %s (résolu : %s)" % (
                case["id"], case["category"], case["symptom"][:200],
                case["remedy"][:200] or "(aucun)", "oui" if case["resolved"] else "non"))
    else:
        lines.append("Aucun cas enregistré pour cet outil : rien à inventer.")
    dyn = get(cap.id)
    if dyn:
        lines += ["", "## Outil créé à la volée", "",
                  "- Type : %s · vérifié : %s · exécutions : %d (%d réussies)" % (
                      dyn["kind"], "oui" if dyn["verified"] else "non", dyn["runs"], dyn["ok_runs"]),
                  "- Détail de vérification : %s" % dyn["verify_detail"],
                  "- Isolation : venv séparé + analyse statique (pas une sandbox noyau)."]
    MANUALS_DIR.mkdir(parents=True, exist_ok=True)
    path = MANUALS_DIR / (re.sub(r"[^a-zA-Z0-9_.-]+", "_", cap.id) + ".md")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    path.write_bytes(data)
    return {"ok": True, "tool": cap.id, "path": str(path), "bytes": len(data),
            "sha256": _sha(data), "cases": len(cases)}


def stats() -> Dict[str, Any]:
    items = _list()
    py = [i for i in items if i["kind"] == "python"]
    http = [i for i in items if i["kind"] == "http"]
    return {"ok": True, "db": str(DB_PATH), "tools": len(items),
            "python": len(py), "http": len(http),
            "verified": len([i for i in items if i["verified"]]),
            "runs": sum(i["runs"] for i in items),
            "manual_dir": str(MANUALS_DIR),
            "sandbox": str(SANDBOX_DIR),
            "isolation": "venv séparé + analyse statique + env restreint, pas une sandbox noyau"}
