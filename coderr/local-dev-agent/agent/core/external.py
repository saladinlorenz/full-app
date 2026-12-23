"""Analyse d'une réponse externe collée par l'utilisateur.

Aucun fournisseur cloud n'est détecté ni nommé : on reçoit du texte brut et on
devine sa nature (patch unifié, code, plan, liste d'étapes, texte). Ces
fonctions sont pures : elles ne lisent ni n'écrivent sur le disque (sauf via
un callback `read_file` fourni par l'appelant). L'application réelle passe
toujours par les outils locaux et une confirmation.
"""

from __future__ import annotations

import re
from typing import Any, Callable

PATCH = "patch"
PYTHON = "python"
CODE = "code"
PLAN = "plan"
STEPS = "steps"
TEXT = "text"

_FENCE = re.compile(r"```([\w+-]*)[ \t]*([^\n`]*)\n(.*?)```", re.DOTALL)
_PATH_HINT = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,6}")
_STEP_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*+])\s+(.*)$")
_BULLET_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
_LANG_EXT = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js",
    "typescript": ".ts", "ts": ".ts", "json": ".json", "html": ".html",
    "css": ".css", "bash": ".sh", "sh": ".sh", "shell": ".sh", "toml": ".toml",
    "yaml": ".yaml", "yml": ".yml", "sql": ".sql", "text": ".txt", "": ".txt",
}


def _strip_diff_path(raw: str) -> str:
    path = raw.split("\t")[0].strip()
    for prefix in ("a/", "b/"):
        if path.startswith(prefix):
            path = path[len(prefix):]
    return path.strip('"')


def detect_kind(text: str) -> str:
    """Devine la nature du texte collé."""
    stripped = (text or "").strip()
    if not stripped:
        return TEXT
    if "diff --git" in stripped or ("@@" in stripped and ("+++ " in stripped or "--- " in stripped)):
        return PATCH
    if "```" in stripped:
        langs = [m.group(1).lower() for m in _FENCE.finditer(stripped)]
        if any(lang in ("python", "py") for lang in langs):
            return PYTHON
        return CODE
    lines = stripped.splitlines()
    code_signals = sum(
        1 for line in lines if re.match(r"^\s*(def |class |import |from |return |if __name__)", line)
    )
    if code_signals >= 2:
        return PYTHON
    headings = sum(1 for line in lines if _HEADING.match(line))
    bullets = sum(1 for line in lines if _BULLET_LINE.match(line))
    numbered = sum(1 for line in lines if re.match(r"^\s*\d+[.)]\s+", line))
    if headings >= 1 or bullets >= 3:
        return PLAN
    if numbered >= 2:
        return STEPS
    return TEXT


def parse_unified_patch(text: str) -> list[dict[str, Any]]:
    """Parse un patch unifié en structures {path, is_new, hunks[{before, after}]}."""
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git") or line.startswith("Index: "):
            current = None
            i += 1
            continue
        if line.startswith("--- "):
            source = _strip_diff_path(line[4:])
            is_new = source == "/dev/null"
            current = {"path": "", "is_new": is_new, "hunks": []}
            i += 1
            continue
        if line.startswith("+++ "):
            path = _strip_diff_path(line[4:])
            if current is None:
                current = {"path": path, "is_new": False, "hunks": []}
                files.append(current)
            else:
                current["path"] = path
                if current not in files:
                    files.append(current)
            i += 1
            continue
        if line.startswith("@@") and current is not None:
            i += 1
            before: list[str] = []
            after: list[str] = []
            while i < len(lines):
                hunk_line = lines[i]
                if hunk_line.startswith(("@@", "diff --git", "--- ", "+++ ", "Index: ")):
                    break
                if hunk_line.startswith("+"):
                    after.append(hunk_line[1:])
                elif hunk_line.startswith("-"):
                    before.append(hunk_line[1:])
                elif hunk_line.startswith(" "):
                    before.append(hunk_line[1:])
                    after.append(hunk_line[1:])
                elif hunk_line.startswith("\\"):
                    pass
                elif hunk_line == "":
                    before.append("")
                    after.append("")
                else:
                    before.append(hunk_line)
                    after.append(hunk_line)
                i += 1
            current["hunks"].append({"before": before, "after": after})
            continue
        i += 1
    return [f for f in files if f["path"]]


def _apply_hunk(lines: list[str], before: list[str], after: list[str]) -> list[str]:
    if not before:
        return lines + after
    for start in range(len(lines) - len(before) + 1):
        if lines[start:start + len(before)] == before:
            return lines[:start] + after + lines[start + len(before):]
    return lines


def apply_patch(text: str, read_file: Callable[[str], str | None]) -> list[dict[str, str]]:
    """Calcule le contenu résultant d'un patch. `read_file(path)` renvoie le
    contenu actuel ou None si absent. N'écrit rien."""
    results: list[dict[str, str]] = []
    for entry in parse_unified_patch(text):
        path = entry["path"]
        original = None if entry["is_new"] else read_file(path)
        if original is None:
            content: list[str] = []
            for hunk in entry["hunks"]:
                content.extend(hunk["after"])
            results.append({"path": path, "action": "create", "content": "\n".join(content) + "\n"})
        else:
            lines = original.splitlines()
            for hunk in entry["hunks"]:
                lines = _apply_hunk(lines, hunk["before"], hunk["after"])
            results.append({"path": path, "action": "update", "content": "\n".join(lines) + "\n"})
    return results


def extract_code_files(text: str) -> list[dict[str, str]]:
    """Extrait les blocs de code clôturés avec un nom de fichier deviné."""
    results: list[dict[str, str]] = []
    body = text or ""
    for index, match in enumerate(_FENCE.finditer(body), start=1):
        lang = match.group(1).lower()
        hint = match.group(2).strip()
        code = match.group(3).rstrip("\n")
        path = ""
        if hint and _PATH_HINT.fullmatch(hint):
            path = hint
        else:
            first = code.splitlines()[0] if code else ""
            commented = re.match(r"^\s*(?:#|//|<!--)\s*(.*)$", first)
            if commented:
                candidate = commented.group(1).strip()
                found = _PATH_HINT.search(candidate)
                if found and " " not in candidate:
                    path = found.group(0)
        if not path:
            ext = _LANG_EXT.get(lang, ".txt")
            path = f"snippet_{index}{ext}"
        results.append({"path": path, "lang": lang or "text", "content": code + "\n"})
    return results


def parse_plan_steps(text: str) -> list[str]:
    """Extrait une liste d'étapes depuis un plan Markdown ou une liste numérotée."""
    steps: list[str] = []
    for line in (text or "").splitlines():
        match = _STEP_LINE.match(line)
        if match:
            step = match.group(1).strip()
            if step:
                steps.append(step)
    return steps


def summarize(text: str, read_file: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Résumé exploitable par l'interface : nature + suggestions d'actions."""
    kind = detect_kind(text)
    reader = read_file or (lambda _path: None)
    info: dict[str, Any] = {"kind": kind, "preview": (text or "").strip()[:400]}
    if kind == PATCH:
        files = apply_patch(text, reader)
        info["patch_files"] = [
            {"path": f["path"], "action": f["action"]} for f in files
        ]
        info["actions"] = ["add_context", "apply_patch", "run_tests", "keep_note"]
    elif kind in (PYTHON, CODE):
        files = extract_code_files(text)
        info["code_files"] = [{"path": f["path"]} for f in files]
        info["actions"] = ["add_context", "create_files", "run_tests", "keep_note"]
    elif kind in (PLAN, STEPS):
        info["steps"] = parse_plan_steps(text)
        info["actions"] = ["add_context", "apply_plan", "keep_note"]
    else:
        info["actions"] = ["add_context", "keep_note"]
    return info
