"""Mémoire projet en trois fichiers : PROJECT.md, DECISIONS.md, TASKS.md.

Règles de la mémoire (résumé, aussi dans docs/coding_rules.md) :

- PROJECT.md   : architecture, stack, conventions, commandes principales ;
- DECISIONS.md : uniquement des choix durables (raison + alternatives rejetées) ;
- TASKS.md     : tâche en cours, état, étapes, prochaines étapes, blocages.

Comportement attendu de l'agent :

- lecture automatique des trois fichiers au démarrage d'une tâche
  (`start_task` / `load`) ;
- mise à jour de TASKS.md après chaque étape importante
  (`record_step`, `record_blocker`, `finish_task`) ;
- DECISIONS.md ne reçoit que des choix durables (`record_decision`) —
  l'état éphémère (résumés, faits d'historique) va dans TASKS.md ;
- aucun secret, token ou mot de passe n'est jamais écrit : `redact`
  s'applique à chaque écriture et à chaque lecture.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from agent.config import PROJECT_ROOT, get_settings

PROJECT_FILE = "PROJECT.md"
DECISIONS_FILE = "DECISIONS.md"
TASKS_FILE = "TASKS.md"
FILE_NAMES = (PROJECT_FILE, DECISIONS_FILE, TASKS_FILE)

SECTION_PREFIX = "## "

# Budget de la vue contexte (load) : les trois fichiers réunis.
MAX_MEMORY_LINES = 200
LOAD_BUDGETS: dict[str, int] = {PROJECT_FILE: 90, DECISIONS_FILE: 60, TASKS_FILE: 50}
KEEP_HEAD = (PROJECT_FILE,)  # PROJECT.md garde le début (structure) ; les autres la fin

# Plafonds d'écriture par section.
MAX_SECTION_LINES = 20        # listes de faits (TASKS.md)
MAX_PROJECT_SECTION_LINES = 30  # documentation (PROJECT.md)
MAX_DECISION_LINES = 40       # choix durables (DECISIONS.md)

PROJECT_TEMPLATE = """# PROJECT.md — mémoire projet

# Lu automatiquement par l'agent au démarrage d'une tâche.
# Jamais de secret, token ou mot de passe dans ce fichier.

## Objectif

## Stack technique

## Architecture

## Fichiers importants

## Convention de code

## Commandes utiles
"""

DECISIONS_TEMPLATE = """# DECISIONS.md — décisions techniques durables

# Règle : uniquement les choix stables (architecture, stack, conventions),
# avec la raison et les alternatives rejetées. L'état courant va dans TASKS.md.
# Jamais de secret, token ou mot de passe dans ce fichier.

## Décisions
"""

TASKS_TEMPLATE = """# TASKS.md — tâche en cours

# Lu au démarrage d'une tâche, mis à jour après chaque étape importante.
# Jamais de secret, token ou mot de passe dans ce fichier.

## Tâche en cours

## État

## Étapes réalisées

## Contexte

## Erreurs récentes

## Prochaines étapes

## Blocages
"""

TEMPLATES: dict[str, str] = {
    PROJECT_FILE: PROJECT_TEMPLATE,
    DECISIONS_FILE: DECISIONS_TEMPLATE,
    TASKS_FILE: TASKS_TEMPLATE,
}

# Section -> fichier cible. Toute section inconnue va dans TASKS.md :
# DECISIONS.md ne reçoit jamais d'information éphémère par accident.
SECTION_FILE: dict[str, str] = {
    "Objectif": PROJECT_FILE,
    "Stack technique": PROJECT_FILE,
    "Architecture": PROJECT_FILE,
    "Fichiers importants": PROJECT_FILE,
    "Convention de code": PROJECT_FILE,
    "Commandes utiles": PROJECT_FILE,
    "Commandes principales": PROJECT_FILE,
    "Décisions": DECISIONS_FILE,
    "Tâche en cours": TASKS_FILE,
    "État": TASKS_FILE,
    "Étapes réalisées": TASKS_FILE,
    "Contexte": TASKS_FILE,
    "Erreurs récentes": TASKS_FILE,
    "Prochaines étapes": TASKS_FILE,
    "Blocages": TASKS_FILE,
}

# --------------------------------------------------------------------------- #
# Secrets : rien ne doit jamais être écrit ni relu tel quel dans la mémoire.
# --------------------------------------------------------------------------- #

_SECRET_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}"), "***"),
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._\-]{8,}"), r"\1\2***"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|clé d'api|access[_-]?token|auth[_-]?token|refresh[_-]?token"
            r"|token|jeton|secret|mot de passe|password|passwd|pwd|pin)"
            r"(\s*[=:]\s*)([^\s\"']{4,})"
        ),
        r"\1\2***",
    ),
    (re.compile(r"(?i)(--?(?:password|token|api-key|secret))(\s+)(\S{4,})"), r"\1\2***"),
]


def redact(text: str) -> str:
    """Masque les secrets (cles API, tokens, mots de passe) d'un texte."""
    for pattern, replacement in _SECRET_RULES:
        text = pattern.sub(replacement, text)
    return text


# --------------------------------------------------------------------------- #
# Racine de la mémoire
# --------------------------------------------------------------------------- #


def resolve_root(workspace_root: str | Path) -> Path:
    """Dossier qui contient les trois fichiers de mémoire.

    1. le workspace s'il contient déjà PROJECT.md / DECISIONS.md / TASKS.md ;
    2. la racine du dépôt si WORKSPACE_ROOT est le workspace par défaut du
       dépôt (`<dépôt>/workspace`) : l'agent travaille alors sur son propre
       code et la mémoire vit à la racine, à côté de README.md ;
    3. sinon le workspace (les fichiers y sont créés au premier usage).
    """
    workspace = Path(workspace_root).resolve()
    if any((workspace / name).exists() for name in FILE_NAMES):
        return workspace
    project = Path(PROJECT_ROOT).resolve()
    if workspace == project / "workspace":
        return project
    return workspace


def load_texts(workspace_root: str | Path) -> str:
    """Lit les trois fichiers sans jamais les créer (usage interne, scoring)."""
    root = resolve_root(workspace_root)
    parts: list[str] = []
    for name in FILE_NAMES:
        path = root / name
        if path.is_file():
            parts.append(_budget(_read_text(path), name))
    if not parts:
        return ""
    return redact("\n".join(part.rstrip("\n") for part in parts) + "\n")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _budget(text: str, name: str) -> str:
    """Limite un fichier à sa part du budget de la vue contexte."""
    limit = LOAD_BUDGETS.get(name, MAX_MEMORY_LINES)
    lines = text.splitlines()
    if len(lines) <= limit:
        return text
    kept = lines[:limit] if name in KEEP_HEAD else lines[-limit:]
    return "\n".join(kept)


def _stamp(with_time: bool = False) -> str:
    now = datetime.now()
    return now.strftime("%Y-%m-%d %H:%M") if with_time else now.strftime("%Y-%m-%d")


class ProjectMemory:
    """Mémoire projet persistante : PROJECT.md, DECISIONS.md, TASKS.md."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.workspace_root = Path(workspace_root)
        self.root = resolve_root(self.workspace_root)

    # ------------------------------------------------------------- fichiers
    @property
    def project_path(self) -> Path:
        return self.root / PROJECT_FILE

    @property
    def decisions_path(self) -> Path:
        return self.root / DECISIONS_FILE

    @property
    def tasks_path(self) -> Path:
        return self.root / TASKS_FILE

    @property
    def paths(self) -> dict[str, Path]:
        return {name: self.root / name for name in FILE_NAMES}

    def ensure(self) -> None:
        """Cree les fichiers manquants a partir des modeles."""
        self.root.mkdir(parents=True, exist_ok=True)
        for name, template in TEMPLATES.items():
            path = self.root / name
            if not path.exists():
                path.write_text(redact(template), encoding="utf-8")

    # ------------------------------------------------------- lecture (contexte)
    def load(self) -> str:
        """Vue combinee des trois fichiers, dans le budget MAX_MEMORY_LINES."""
        self.ensure()
        parts = [_budget(_read_text(self.root / name), name) for name in FILE_NAMES]
        return redact("\n".join(part.rstrip("\n") for part in parts) + "\n")

    def sections(self) -> dict[str, list[str]]:
        """Sections de la vue combinee (titre des fichiers ignores)."""
        parsed: dict[str, list[str]] = {}
        current: str | None = None
        for line in self.load().splitlines():
            if line.startswith(SECTION_PREFIX) and not line.startswith("### "):
                current = line[len(SECTION_PREFIX) :].strip()
                parsed.setdefault(current, [])
            elif current is not None:
                parsed[current].append(line)
        return parsed

    # ----------------------------------------------------------- ecriture
    def _parse(self, text: str) -> dict[str, list[str]]:
        sections: dict[str, list[str]] = {"": []}
        current: str | None = None
        for line in text.splitlines():
            if line.startswith(SECTION_PREFIX) and not line.startswith("### "):
                current = line[len(SECTION_PREFIX) :].strip()
                sections.setdefault(current, [])
            elif current is None:
                sections[""].append(line)
            else:
                sections[current].append(line)
        return sections

    @staticmethod
    def _render(sections: dict[str, list[str]]) -> str:
        parts: list[str] = list(sections.get("", []))
        for name, body in sections.items():
            if name == "":
                continue
            parts.append(f"{SECTION_PREFIX}{name}")
            filled = [line for line in body if line.strip()]
            if filled:
                parts.append("")
                parts.extend(filled)
            parts.append("")
        return redact("\n".join(parts).strip() + "\n")

    def _target(self, section: str) -> tuple[Path, int, bool]:
        """Fichier, plafond de lignes et extremite conservee pour une section."""
        name = SECTION_FILE.get(section, TASKS_FILE)
        if name == DECISIONS_FILE:
            return self.root / name, MAX_DECISION_LINES, False
        if name == PROJECT_FILE:
            return self.root / name, MAX_PROJECT_SECTION_LINES, True
        return self.root / name, MAX_SECTION_LINES, False

    @staticmethod
    def _trim(sections: dict[str, list[str]], limit: int, keep_head: bool) -> dict[str, list[str]]:
        for name, body in sections.items():
            if name == "":
                continue
            filled = [line for line in body if line.strip()]
            if len(filled) > limit:
                sections[name] = filled[:limit] if keep_head else filled[-limit:]
        return sections

    def _save(self, path: Path, sections: dict[str, list[str]], section: str) -> None:
        _, limit, keep_head = self._target(section)
        self.root.mkdir(parents=True, exist_ok=True)
        path.write_text(
            self._render(self._trim(sections, limit, keep_head)), encoding="utf-8"
        )

    def update_section(self, section: str, content: str) -> None:
        """Remplace le contenu d'une section (secret masque)."""
        self.ensure()
        path, _, _ = self._target(section)
        sections = self._parse(_read_text(path))
        sections[section] = (
            [""] + content.strip().splitlines() if content.strip() else [""]
        )
        self._save(path, sections, section)

    def append_line(self, section: str, line: str) -> None:
        """Ajoute une ligne (sans doublon) a la section indiquee."""
        if not line.strip():
            return
        self.ensure()
        path, _, _ = self._target(section)
        sections = self._parse(_read_text(path))
        body = sections.setdefault(section, [])
        if any(line.strip() == existing.strip() for existing in body):
            return
        body.append(line)
        self._save(path, sections, section)

    # --------------------------------------------------- cycle de vie d'une tache
    def start_task(self, request: str) -> str:
        """Demarre une tache : lit les trois fichiers, remet TASKS.md a jour.

        Retourne la memoire combinee a injecter dans le contexte.
        """
        self.ensure()
        sections = self._parse(_read_text(self.tasks_path))
        sections["Tâche en cours"] = [f"- {request.strip()[:300] or '(non precise)'}"]
        sections["État"] = [f"- en cours — démarrée le {_stamp(True)}"]
        sections["Étapes réalisées"] = []
        sections["Erreurs récentes"] = []
        sections["Prochaines étapes"] = [
            "- analyser le projet (arbre, mémoire, RAG) puis proposer un plan"
        ]
        sections["Blocages"] = []
        self._save(self.tasks_path, sections, "Tâche en cours")
        return self.load()

    def record_step(self, step: str, ok: bool = True) -> None:
        """Met a jour TASKS.md apres une etape importante."""
        if not step.strip():
            return
        self.ensure()
        sections = self._parse(_read_text(self.tasks_path))
        body = sections.setdefault("Étapes réalisées", [])
        entry = f"- [{'fait' if ok else 'échec'}] {step.strip()[:200]}"
        if not any(entry == existing.strip() for existing in body):
            body.append(entry)
        done = len([line for line in body if line.strip()])
        sections["État"] = [f"- en cours — {done} étape(s) au {_stamp(True)}"]
        self._save(self.tasks_path, sections, "Étapes réalisées")

    def record_blocker(self, text: str) -> None:
        """Note un blocage dans TASKS.md et bascule l'etat en 'bloquee'."""
        if not text.strip():
            return
        self.ensure()
        sections = self._parse(_read_text(self.tasks_path))
        body = sections.setdefault("Blocages", [])
        entry = f"- {text.strip()[:300]}"
        if not any(entry == existing.strip() for existing in body):
            body.append(entry)
        sections["État"] = [f"- bloquée — {text.strip()[:120]}"]
        self._save(self.tasks_path, sections, "Blocages")

    def finish_task(self, summary: str, ok: bool = True) -> None:
        """Cloture la tache : etat final + prochaines etapes dans TASKS.md."""
        self.ensure()
        sections = self._parse(_read_text(self.tasks_path))
        sections["État"] = [
            f"- {'terminée' if ok else 'interrompue'} le {_stamp(True)}"
        ]
        if summary.strip():
            sections["Prochaines étapes"] = [f"- {summary.strip()[:300]}"]
        self._save(self.tasks_path, sections, "Prochaines étapes")

    # ---------------------------------------------------------- decisions
    def record_decision(self, decision: str, reason: str = "", rejected: str = "") -> str:
        """Consigne un choix DURABLE dans DECISIONS.md.

        Seuls les choix stables (architecture, stack, convention) vont ici :
        l'etat courant, les erreurs et les resumes restent dans TASKS.md.
        """
        decision = (decision or "").strip()
        if not decision:
            return "ERREUR : décision vide, rien à enregistrer."
        self.ensure()
        sections = self._parse(_read_text(self.decisions_path))
        body = sections.setdefault("Décisions", [])
        entry = f"- {_stamp()} — {decision[:200]}"
        if reason.strip():
            entry += f" — raison : {reason.strip()[:200]}"
        if rejected.strip():
            entry += f" — alternatives rejetées : {rejected.strip()[:200]}"
        if any(decision[:80] in existing for existing in body if existing.strip()):
            return "Décision déjà présente dans DECISIONS.md."
        body.append(entry)
        self._save(self.decisions_path, sections, "Décisions")
        return f"Décision durable enregistrée dans DECISIONS.md : {decision[:120]}"


def record_decision_tool(decision: str, reason: str = "", rejected: str = "") -> str:
    """Outil agent : ecrit une decision durable dans DECISIONS.md."""
    return ProjectMemory(get_settings().workspace_root).record_decision(
        decision, reason, rejected
    )
