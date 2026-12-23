"""Moteur de contexte : ContextPack hiérarchisé, sélection de fichiers,
extraction intelligente (AST), compression des sorties et budget strict."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from agent.memory import load_texts

Message = dict[str, str]

MAX_TOOL_OUTPUT_LINES = 100
MAX_TOOL_OUTPUT_CHARS = 4000
MAX_FILE_CHARS = 50_000
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".agent", ".pytest_cache"}

EXTENSION_SCORES = {
    ".py": 3, ".js": 2, ".ts": 2, ".json": 1, ".toml": 2,
    ".cfg": 1, ".ini": 1, ".txt": 1, ".md": 1, ".yaml": 1, ".yml": 1,
}

BLANK_RUN = re.compile(r"\n{3,}")
PROGRESS_LINE = re.compile(
    r"(Downloading|Collecting |Using cached|Requirement already satisfied|"
    r"Installing collected|\d+%|\[={2,}|\*{3,})",
    re.IGNORECASE,
)
LOGCAT_LINE = re.compile(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+")
LOGCAT_ERROR = re.compile(r"\s[EF]/|Exception|FATAL|\berror\b", re.IGNORECASE)
PYTEST_KEEP = re.compile(r"FAILED|ERROR|^E\s|assert|passed|failed|error|={5,}", re.MULTILINE)
PATH_IN_TEXT = re.compile(
    r"\b[\w\-]+(?:[/\\][\w\-.]+)*\.(?:py|md|txt|json|toml|js|ts|html|css|cfg|ini|yaml|yml|apk)\b"
)
ERROR_LINE = re.compile(r"\b(?:ERREUR|ERROR|FAILED|Traceback|Exception)\b", re.IGNORECASE)
COMMAND_LINE = re.compile(
    r"(?:Exécuter|cmd|shell|powershell|git|adb|pip|pytest)\s*(?:\[|:)?[^\n]{3,120}"
)
DECISION_LINE = re.compile(r"\b(?:décid|decid|choisi|choix|je vais|plan)", re.IGNORECASE)


def approx_tokens(text: str) -> int:
    """1 token ~ 4 caractères ; +1 par sécurité (estimation prudente)."""
    return len(text) // 4 + 1


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{2,}", text.lower()))


def _read_safe(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:1024]:
        return None
    return raw.decode("utf-8", errors="replace")[:MAX_FILE_CHARS]


def _take_lines(lines: list[str], budget_chars: int, from_end: bool) -> tuple[list[str], int]:
    taken: list[str] = []
    used = 0
    sequence = list(reversed(lines)) if from_end else list(lines)
    for line in sequence:
        cost = len(line) + 1
        if used + cost > budget_chars:
            if not taken:
                remainder = max(budget_chars - used, 0)
                if remainder > 10:
                    piece = line[-remainder:] if from_end else line[:remainder]
                    taken.append(piece)
                    used += remainder
            break
        taken.append(line)
        used += cost
    if from_end:
        taken.reverse()
    return taken, used


def truncate_text(text: str, max_tokens: int) -> tuple[str, bool]:
    """Tronque proprement au niveau des lignes : début + fin + marqueur [tronqué]."""
    if not text:
        return "", False
    if max_tokens <= 0:
        return "", True
    if approx_tokens(text) <= max_tokens:
        return text, False
    if max_tokens <= 6:
        return "[tronqué]", True
    marker = "[tronqué]"
    max_chars = (max_tokens - 4) * 4 - len(marker)
    lines = text.splitlines()
    head_lines, head_used = _take_lines(lines, max_chars * 2 // 3, from_end=False)
    tail_lines, _ = _take_lines(lines, max_chars - head_used, from_end=True)
    if len(head_lines) + len(tail_lines) > len(lines):
        tail_lines = []
    return "\n".join(head_lines + [marker] + tail_lines), True


# ---------------------------------------------------------------------------
# Compression des sorties d'outils
# ---------------------------------------------------------------------------

def _detect_output_kind(output: str) -> str:
    if "diff --git" in output:
        return "git_diff"
    if LOGCAT_LINE.match(output.strip()[:60] if output.strip() else ""):
        return "logcat"
    if re.search(r"=+ .*(test session|passed|failed)", output) or re.search(
        r"\d+ (passed|failed)", output
    ):
        return "pytest"
    return "generic"


def _finalize_output(lines: list[str]) -> str:
    text = "\n".join(lines)
    text = BLANK_RUN.sub("\n\n", text).strip()
    truncated = False
    if len(lines) > MAX_TOOL_OUTPUT_LINES:
        keep = MAX_TOOL_OUTPUT_LINES // 2
        lines = lines[:keep] + ["[tronqué]"] + lines[-keep:]
        text = "\n".join(lines)
        truncated = True
    if len(text) > MAX_TOOL_OUTPUT_CHARS:
        head = text[: MAX_TOOL_OUTPUT_CHARS * 2 // 3]
        tail = text[-(MAX_TOOL_OUTPUT_CHARS // 3) :]
        cut = head.rfind("\n")
        head = head[:cut] if cut > 0 else head
        text = f"{head}\n[tronqué]\n{tail}"
        truncated = True
    return text


def compress_tool_output(output: str, kind: str = "auto") -> str:
    """Compresse une sortie d'outil avant entrée dans le contexte."""
    if not output.strip():
        return output.strip()
    if kind == "auto":
        kind = _detect_output_kind(output)
    lines = [line for line in output.splitlines() if not PROGRESS_LINE.search(line)]
    if kind == "pytest":
        kept = [line for line in lines if PYTEST_KEEP.search(line)]
        lines = kept or lines
    elif kind == "git_diff":
        kept = [
            line
            for line in lines
            if line.startswith(("diff --git", "+++", "---", "+", "-", "@@", "rename ", "new file", "deleted"))
        ]
        lines = kept or lines
    elif kind == "logcat":
        errors = [line for line in lines if LOGCAT_ERROR.search(line)]
        lines = errors + lines[-20:]
    return _finalize_output(lines)


# ---------------------------------------------------------------------------
# Sélection des fichiers pertinents
# ---------------------------------------------------------------------------

@dataclass
class FileSelection:
    path: str
    score: float
    reasons: list[str] = field(default_factory=list)


MIN_SELECTION_SCORE = 4


def _local_imports(py_file: Path, root: Path) -> list[str]:
    text = _read_safe(py_file)
    if not text:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found: list[str] = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        for name in names:
            rel = name.replace(".", "/") + ".py"
            if rel not in found and (root / rel).is_file():
                found.append(rel)
    return found


def select_relevant_files(
    task: str,
    workspace_root: str | Path,
    max_files: int = 5,
    recent_errors: list[str] | None = None,
) -> list[FileSelection]:
    """Sélectionne les fichiers pertinents pour la tâche, avec raisons."""
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        return []
    task_tokens = _tokens(task)
    mentioned = {m.lower() for m in re.findall(r"[\w\-]+\.[\w]+", task)}
    memory_text = load_texts(root)
    errors_text = " ".join(recent_errors or [])
    test_related = bool(task_tokens & {"test", "tests", "pytest", "tester"})

    candidates: list[Path] = []
    mtimes: dict[Path, float] = {}
    for item in root.rglob("*"):
        if not item.is_file() or any(part in SKIP_DIRS for part in item.parts):
            continue
        try:
            stat = item.stat()
        except OSError:
            continue
        if stat.st_size > MAX_FILE_CHARS:
            continue
        candidates.append(item)
        mtimes[item] = stat.st_mtime
    recent_paths = set(sorted(candidates, key=lambda p: mtimes[p], reverse=True)[:5])

    selections: list[FileSelection] = []
    for item in candidates:
        rel = str(item.relative_to(root)).replace("\\", "/")
        name = item.name.lower()
        score = 0.0
        reasons: list[str] = []
        if name in mentioned or rel.lower() in mentioned:
            score += 10
            reasons.append("mentionné dans la demande")
        stem_tokens = _tokens(item.stem)
        overlap = stem_tokens & task_tokens
        if overlap:
            score += min(2 * len(overlap), 6)
            reasons.append("nom lié aux mots-clés de la demande")
        if name == "requirements.txt" and task_tokens & {
            "pip", "install", "requirements", "dépendance", "dépendances", "dependance"
        }:
            score += 3
            reasons.append("dépendances pertinentes pour la demande")
        elif item.suffix.lower() in EXTENSION_SCORES:
            score += EXTENSION_SCORES[item.suffix.lower()]
        content = _read_safe(item)
        if content:
            hits = len((task_tokens - stem_tokens) & _tokens(content[:20_000]))
            if hits >= 2:
                score += min(hits // 2, 4)
                reasons.append("mots-clés de la demande dans le contenu")
        if item in recent_paths:
            score += 2
            reasons.append("modifié récemment")
        if rel in memory_text or name in memory_text.lower():
            score += 3
            reasons.append("mentionné dans la mémoire projet")
        if rel in errors_text or name in errors_text:
            score += 4
            reasons.append("lié à une erreur récente")
        if test_related and (name.startswith("test_") or rel.startswith("tests/")):
            score += 2
            reasons.append("fichier de test (demande liée aux tests)")
        if score >= MIN_SELECTION_SCORE:
            selections.append(FileSelection(rel, score, reasons))

    selections.sort(key=lambda s: (-s.score, s.path))
    chosen = selections[:max_files]

    if chosen:
        main = chosen[0]
        chosen_names = {s.path for s in chosen}
        if main.path.endswith(".py"):
            for imp in _local_imports(root / main.path, root):
                if len(chosen) >= max_files:
                    break
                if imp not in chosen_names:
                    chosen.append(FileSelection(imp, 1.0, [f"importé par {main.path}"]))
                    chosen_names.add(imp)
        for sel in list(chosen):
            if not sel.path.endswith(".py") or Path(sel.path).name.startswith("test"):
                continue
            stem = Path(sel.path).stem
            for candidate in (f"tests/test_{stem}.py", f"test_{stem}.py", f"tests/{stem}_test.py"):
                if len(chosen) >= max_files:
                    break
                if candidate not in chosen_names and (root / candidate).is_file():
                    chosen.append(FileSelection(candidate, 1.0, [f"test lié à {sel.path}"]))
                    chosen_names.add(candidate)
    return chosen


# ---------------------------------------------------------------------------
# Extraction intelligente du code
# ---------------------------------------------------------------------------

def _extract_python(text: str, task_tokens: set[str], max_lines: int) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _extract_generic(text.splitlines(), task_tokens, max_lines)
    lines = text.splitlines()
    total = len(lines)
    included: set[int] = set()

    def add_range(start: int, end: int) -> None:
        for idx in range(max(start - 1, 0), min(end, total)):
            included.add(idx)

    def add_with_context(idx: int, context: int = 2) -> None:
        add_range(idx + 1 - context, idx + 1 + context)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            add_range(node.lineno, node.end_lineno or node.lineno)

    relevant_ranges: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        end = node.end_lineno or node.lineno
        name_tokens = _tokens(node.name)
        doc = ast.get_docstring(node) or ""
        body_text = "\n".join(lines[node.lineno - 1 : end])
        related = bool(name_tokens & task_tokens) or len(_tokens(doc) & task_tokens) >= 2
        if related:
            relevant_ranges.append((node.lineno, end))
        else:
            add_range(node.lineno, node.lineno)
            if doc:
                doc_start = node.body[0].lineno if node.body else node.lineno + 1
                doc_end = node.body[0].end_lineno or doc_start if node.body else doc_start
                add_range(doc_start, min(doc_end, doc_start + 2))
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        add_range(sub.lineno, sub.lineno)
            if body_text and ERROR_LINE.search(body_text):
                relevant_ranges.append((node.lineno, end))
    for start, end in relevant_ranges:
        add_range(start, end)

    for idx, line in enumerate(lines):
        if ERROR_LINE.search(line) or re.search(r"\b(?:TODO|FIXME|NOTE|IMPORTANT)\b", line):
            add_with_context(idx)
        elif line.strip().startswith("#") and len(_tokens(line) & task_tokens) >= 2:
            add_with_context(idx, 1)

    add_range(1, 3)
    add_range(total - 2, total)

    selected = sorted(included)
    kept = [lines[i] for i in selected if i < total]
    if len(kept) > max_lines:
        kept = kept[:max_lines] + ["[tronqué]"]
    return "\n".join(kept)


def _extract_generic(lines: list[str], task_tokens: set[str], max_lines: int) -> str:
    total = len(lines)
    included: set[int] = set()
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("#", "[", "<!--")) and len(_tokens(line) & task_tokens) >= 1:
            included.update({idx, min(idx + 1, total - 1)})
        if len(_tokens(line) & task_tokens) >= 2 or ERROR_LINE.search(line):
            included.update({max(idx - 1, 0), idx, min(idx + 1, total - 1)})
    included.update(range(min(3, total)))
    included.update(range(max(total - 3, 0), total))
    kept = [lines[i] for i in sorted(included)]
    if len(kept) > max_lines:
        kept = kept[:max_lines] + ["[tronqué]"]
    return "\n".join(kept)


def smart_extract_file(path: str | Path, task: str, max_lines: int = 200) -> str:
    """Extrait les parties utiles d'un fichier pour la tâche (AST pour Python)."""
    target = Path(path)
    text = _read_safe(target)
    if text is None:
        return "(fichier binaire ou illisible)"
    task_tokens = _tokens(task)
    if target.suffix.lower() == ".py":
        return _extract_python(text, task_tokens, max_lines)
    return _extract_generic(text.splitlines(), task_tokens, max_lines)


# ---------------------------------------------------------------------------
# Compression de l'historique
# ---------------------------------------------------------------------------

def extract_history_facts(messages: list[Message]) -> dict[str, list[str]]:
    """Extrait décisions, fichiers, erreurs et commandes avant suppression."""
    facts: dict[str, list[str]] = {
        "decisions": [],
        "files": [],
        "errors": [],
        "commands": [],
    }
    for message in messages:
        content = message.get("content", "")
        for match in PATH_IN_TEXT.finditer(content):
            path = match.group(0).replace("\\", "/")
            if path not in facts["files"]:
                facts["files"].append(path)
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if ERROR_LINE.search(stripped):
                short = stripped[:140]
                if short not in facts["errors"]:
                    facts["errors"].append(short)
            elif message.get("role") == "assistant" and DECISION_LINE.search(stripped):
                short = stripped[:140]
                if short not in facts["decisions"]:
                    facts["decisions"].append(short)
        for match in re.finditer(r"(?:run_cmd|run_shell|run_git|run_adb|run_pip|run_pytest)[^\n]{0,120}", content):
            short = match.group(0)[:140]
            if short not in facts["commands"]:
                facts["commands"].append(short)
    for key, limit in (("decisions", 5), ("files", 10), ("errors", 5), ("commands", 5)):
        facts[key] = facts[key][-limit:]
    return facts


# ---------------------------------------------------------------------------
# ContextPack et budget strict
# ---------------------------------------------------------------------------

@dataclass
class Section:
    name: str
    full_content: str
    cap_share: float
    priority: int
    content: str = ""
    tokens: int = 0
    truncated: bool = False

    def __post_init__(self) -> None:
        self.content = self.full_content
        self.tokens = approx_tokens(self.full_content)

    def resize(self, max_tokens: int) -> None:
        if max_tokens <= 0:
            self.content, self.tokens = "", 0
            self.truncated = bool(self.full_content)
            return
        self.content, truncated = truncate_text(self.full_content, max_tokens)
        self.tokens = approx_tokens(self.content)
        self.truncated = truncated


@dataclass
class ContextPack:
    budget: int
    sections: list[Section]
    history: list[Message]
    summary: str = ""
    files_selected: list[tuple[str, list[str]]] = field(default_factory=list)
    rag_used: list[str] = field(default_factory=list)
    errors_included: int = 0

    @property
    def used_tokens(self) -> int:
        return sum(s.tokens for s in self.sections) + sum(
            approx_tokens(m["content"]) for m in self.history
        ) + approx_tokens(self.summary)

    @property
    def remaining_tokens(self) -> int:
        return max(self.budget - self.used_tokens, 0)

    @property
    def truncated_sections(self) -> list[str]:
        return [s.name for s in self.sections if s.truncated]

    def section(self, name: str) -> str:
        return next((s.content for s in self.sections if s.name == name), "")

    def to_messages(self) -> list[Message]:
        messages: list[Message] = []
        # Certains gabarits de chat (Qwen) n'acceptent qu'UN message systeme,
        # et uniquement en tete. On fusionne donc tous les blocs systeme.
        system_parts: list[str] = []
        system = self.section("systeme")
        if system:
            system_parts.append(system)
        block_parts: list[str] = []
        for name, header in (
            ("memoire", "Mémoire projet :"),
            ("tache", "Tâche actuelle :"),
            ("notes", "Notes / consignes de l'utilisateur :"),
            ("plan", "Plan en cours :"),
            ("fichier_principal", "Fichier principal :"),
            ("fichiers_secondaires", "Fichiers secondaires :"),
            ("erreurs", "Erreurs récentes :"),
            ("rag", "Documentation locale :"),
        ):
            content = self.section(name)
            if content:
                block_parts.append(f"{header}\n{content}")
        if block_parts:
            system_parts.append("\n\n".join(block_parts))
        if self.summary:
            system_parts.append(f"Résumé des échanges précédents :\n{self.summary}")
        if system_parts:
            messages.append({"role": "system", "content": "\n\n".join(system_parts)})
        messages.extend(self.history)
        return messages

    def to_dict(self) -> dict:
        return {
            "budget_tokens": self.budget,
            "used_tokens": self.used_tokens,
            "remaining_tokens": self.remaining_tokens,
            "sections_tronquees": self.truncated_sections,
            "fichiers_selectionnes": [
                {"path": path, "raisons": reasons} for path, reasons in self.files_selected
            ],
            "rag_utilise": self.rag_used,
            "erreurs_incluses": self.errors_included,
            "sections": [
                {"nom": s.name, "tokens": s.tokens, "tronquee": s.truncated, "contenu": s.content}
                for s in self.sections
            ],
            "resume": self.summary,
            "historique": self.history,
        }


def build_context_pack(
    *,
    budget: int,
    system_prompt: str,
    memory_text: str = "",
    task: str = "",
    plan_steps: list[str] | None = None,
    errors: list[str] | None = None,
    rag_excerpts: list[tuple[str, str]] | None = None,
    files: list[tuple[str, list[str], str]] | None = None,
    current_file: str | None = None,
    history: list[Message] | None = None,
    summary: str = "",
    manual_notes: str = "",
) -> ContextPack:
    """Construit le ContextPack en respectant strictement MAX_CONTEXT_TOKENS."""
    files = files or []
    errors = (errors or [])[-5:]
    plan_steps = (plan_steps or [])[:8]
    rag_excerpts = (rag_excerpts or [])[:3]

    current_entry = next((f for f in files if f[0] == current_file), None)
    secondary = [f for f in files if f is not current_entry]

    def render_files(entries: list[tuple[str, list[str], str]]) -> str:
        return "\n\n".join(
            f"— {path} ({', '.join(reasons)})\n```\n{content}\n```" for path, reasons, content in entries
        )

    sections = [
        Section("systeme", system_prompt, 0.15, 0),
        Section("tache", task, 0.15, 1),
        Section("notes", manual_notes, 0.20, 1),
        Section("erreurs", "\n".join(errors), 0.15, 2),
        Section(
            "fichier_principal",
            render_files([current_entry]) if current_entry else "",
            0.30,
            3,
        ),
        Section("memoire", memory_text, 0.15, 4),
        Section(
            "plan",
            "\n".join(f"{i}. {step}" for i, step in enumerate(plan_steps, 1)),
            0.15,
            5,
        ),
        Section(
            "rag",
            "\n---\n".join(f"[{name}] {chunk}" for name, chunk in rag_excerpts),
            0.10,
            6,
        ),
        Section("fichiers_secondaires", render_files(secondary), 0.30, 8),
    ]
    sections = [s for s in sections if s.full_content.strip()]

    full_history = [dict(m) for m in (history or [])]
    safe_budget = max(int(budget * 0.95), 24)

    def history_tokens(hist: list[Message], summ: str) -> int:
        return sum(approx_tokens(m["content"]) for m in hist) + approx_tokens(summ)

    # 1) plafonds par section + historique (10 %)
    for section in sections:
        section.resize(max(int(section.cap_share * safe_budget), 4))
    hist_cap = max(int(0.10 * safe_budget), 8)
    hist = list(full_history)
    if approx_tokens(summary) > hist_cap // 3:
        summary, _ = truncate_text(summary, max(hist_cap // 3, 4))
    while hist and history_tokens(hist, summary) > hist_cap:
        if len(hist) > 1:
            hist.pop(0)
        else:
            excess = history_tokens(hist, summary) - hist_cap
            content = hist[0]["content"]
            cut = min(len(content), excess * 4 + 100)
            if cut < len(content):
                hist[0]["content"] = content[cut:]
            else:
                hist.pop(0)

    # 2) réduction en cas de dépassement : priorité inverse (8 -> 0)
    def total_tokens() -> int:
        return sum(s.tokens for s in sections) + history_tokens(hist, summary)

    for section in sorted(sections, key=lambda s: -s.priority):
        if total_tokens() <= safe_budget:
            break
        section.resize(section.tokens - (total_tokens() - safe_budget))
    while total_tokens() > safe_budget and hist:
        hist.pop(0)
    if total_tokens() > safe_budget and summary:
        summary = ""
    for section in sorted(sections, key=lambda s: -s.priority):
        if total_tokens() <= safe_budget:
            break
        if section.priority >= 1:
            section.resize(section.tokens - (total_tokens() - safe_budget))
    if total_tokens() > safe_budget:
        systeme = next((s for s in sections if s.name == "systeme"), None)
        if systeme:
            others = total_tokens() - systeme.tokens
            systeme.resize(max(safe_budget - others, 4))

    # 3) redistribution du reste : par priorité croissante
    slack = safe_budget - total_tokens()
    for section in sorted(sections, key=lambda s: s.priority):
        if slack <= 0:
            break
        if section.truncated:
            section.resize(min(approx_tokens(section.full_content), section.tokens + slack))
            slack = safe_budget - total_tokens()
    while slack > 0 and len(hist) < len(full_history):
        candidate = full_history[len(full_history) - len(hist) - 1]
        if approx_tokens(candidate["content"]) > slack:
            break
        hist.insert(0, dict(candidate))
        slack = safe_budget - total_tokens()

    return ContextPack(
        budget=safe_budget,
        sections=sections,
        history=hist,
        summary=summary,
        files_selected=[(path, reasons) for path, reasons, _ in files],
        rag_used=[name for name, _ in rag_excerpts],
        errors_included=len(errors),
    )
