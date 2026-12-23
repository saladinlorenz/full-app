from __future__ import annotations

from agent.config import Settings
from agent.context_engine import (
    ContextPack,
    FileSelection,
    approx_tokens,
    build_context_pack,
    compress_tool_output,
    extract_history_facts,
    select_relevant_files,
    smart_extract_file,
)
from agent.llm import LlamaClient, LlmError
from agent.memory import ProjectMemory
from agent.rag import search_docs

Message = dict[str, str]

__all__ = [
    "ContextManager",
    "approx_tokens",
    "smart_extract",
    "Message",
]


def smart_extract(text: str, max_chars: int = 1200) -> str:
    """Extraction simple par lignes (imports, defs, classes, erreurs)."""
    from agent.context_engine import ERROR_LINE

    kept: list[str] = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if i < 5 or ERROR_LINE.search(line) or line.strip().startswith(
            ("import ", "from ", "def ", "class ", "@")
        ):
            kept.append(line)
    if not kept:
        kept = lines[:20]
    result = "\n".join(kept)
    if len(result) > max_chars:
        result = result[:max_chars] + "\n[tronqué]"
    return result


class ContextManager:
    """Construit un ContextPack court et hiérarchisé avant chaque appel modèle.

    Sections et budget : voir agent/context_engine.build_context_pack.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.system_prompt = ""
        self.summary = ""
        self.messages: list[Message] = []
        self.task = ""
        self.plan: list[str] = []
        self.recent_errors: list[str] = []
        self.current_file: str | None = None
        self.files_selected: list[FileSelection] = []
        self.rag_excerpts: list[tuple[str, str]] = []
        self.last_pack: ContextPack | None = None
        self.extra_notes: str = ""
        self._memory = ProjectMemory(settings.workspace_root)

    # ------------------------------------------------------------------ setup

    def set_system(self, text: str) -> None:
        self.system_prompt = text

    def set_task(self, task: str) -> None:
        """Sélectionne fichiers pertinents + extraits RAG pour la tâche."""
        self.task = task
        self.files_selected = select_relevant_files(
            task,
            self.settings.workspace_root,
            max_files=5,
            recent_errors=self.recent_errors,
        )
        self.rag_excerpts = search_docs(task)

    def add_error(self, error: str) -> None:
        compressed = compress_tool_output(error)[-600:]
        self.recent_errors.append(compressed)
        self.recent_errors = self.recent_errors[-5:]

    def add_manual_file(self, path: str) -> str:
        """Ajoute un fichier choisi par l'utilisateur au contexte."""
        target = (self.settings.workspace_root / path).resolve()
        root = self.settings.workspace_root.resolve()
        if root not in target.parents and target != root:
            return f"ERREUR : '{path}' est hors du workspace."
        if not target.is_file():
            return f"ERREUR : fichier introuvable '{path}'."
        if any(sel.path == path for sel in self.files_selected):
            return f"'{path}' est déjà dans le contexte."
        self.files_selected.append(FileSelection(path, 100.0, ["ajout manuel"]))
        return f"'{path}' ajouté au contexte."

    def remove_file(self, path: str) -> str:
        before = len(self.files_selected)
        self.files_selected = [sel for sel in self.files_selected if sel.path != path]
        if self.current_file == path:
            self.current_file = None
        return f"'{path}' retiré du contexte." if len(self.files_selected) < before else f"'{path}' absent du contexte."

    def add_user(self, content: str) -> None:
        self.messages.append({"role": "user", "content": content})

    def add_assistant(self, content: str) -> None:
        self.messages.append({"role": "assistant", "content": content})

    def clear(self) -> None:
        self.messages = []
        self.summary = ""
        self.recent_errors = []
        self.plan = []

    # --------------------------------------------------------------- history

    def _persist_facts(self, old_messages: list[Message]) -> None:
        # Les faits extraits de l'historique sont éphémères : ils vont dans
        # TASKS.md ("Contexte"), jamais dans DECISIONS.md qui est réservé
        # aux choix durables.
        facts = extract_history_facts(old_messages)
        section_map = {
            "decisions": "Contexte",
            "files": "Fichiers importants",
            "errors": "Erreurs récentes",
            "commands": "Commandes utiles",
        }
        for key, section in section_map.items():
            for line in facts[key]:
                self._memory.append_line(section, f"- {line}")

    def summarize(self, llm: LlamaClient) -> None:
        """Compresse l'historique : extrait les faits importants vers les
        fichiers de mémoire (PROJECT.md / TASKS.md), puis résume les messages
        anciens. Les résumés vont dans TASKS.md ("Contexte"), jamais dans
        DECISIONS.md qui est réservé aux choix durables."""
        limit = self.settings.max_history_messages
        if len(self.messages) <= limit:
            return
        keep = max(limit - 2, 2)
        old, self.messages = self.messages[:-keep], self.messages[-keep:]
        self._persist_facts(old)
        transcript = "\n".join(
            f"{m['role']}: {compress_tool_output(m['content'])[:200]}" for m in old
        )
        try:
            new_summary = llm.chat(
                [
                    {
                        "role": "system",
                        "content": "Résume cette conversation en 5 lignes maximum, en français.",
                    },
                    {"role": "user", "content": transcript},
                ]
            )
        except LlmError:
            new_summary = transcript[:400]
        self.summary = f"{self.summary}\n{new_summary}".strip()[-1500:]
        self._memory.append_line("Contexte", f"- Résumé automatique : {new_summary[:200]}")

    # ------------------------------------------------------------------ pack

    def _file_entries(self) -> list[tuple[str, list[str], str]]:
        entries: list[tuple[str, list[str], str]] = []
        for selection in self.files_selected:
            path = self.settings.workspace_root / selection.path
            content = smart_extract_file(path, self.task or " ", max_lines=120)
            entries.append((selection.path, selection.reasons, content))
        return entries

    def to_messages(self) -> list[Message]:
        self.last_pack = build_context_pack(
            budget=self.settings.max_context_tokens,
            system_prompt=self.system_prompt,
            memory_text=self._memory.load(),
            task=self.task,
            plan_steps=self.plan,
            errors=self.recent_errors,
            rag_excerpts=self.rag_excerpts,
            files=self._file_entries(),
            current_file=self.current_file,
            history=self.messages[-self.settings.max_history_messages :],
            summary=self.summary,
            manual_notes=self.extra_notes,
        )
        return self.last_pack.to_messages()

    # --------------------------------------------------------- traçabilité

    def stats(self) -> str:
        pack = self.last_pack
        if pack is None:
            return "Aucun ContextPack construit pour l'instant (envoie d'abord un message)."
        lines = [
            f"Budget total   : {pack.budget} tokens",
            f"Tokens utilisés: {pack.used_tokens}",
            f"Tokens restants: {pack.remaining_tokens}",
            f"Sections tronquées : {', '.join(pack.truncated_sections) or 'aucune'}",
            f"Erreurs incluses : {pack.errors_included}",
            f"Extraits RAG utilisés : {', '.join(pack.rag_used) or 'aucun'}",
            "Fichiers sélectionnés :",
        ]
        if pack.files_selected:
            lines.extend(f"  - {path} : {'; '.join(reasons)}" for path, reasons in pack.files_selected)
        else:
            lines.append("  (aucun)")
        lines.append("Sections (tokens) :")
        lines.extend(
            f"  - {s.name}: {s.tokens}{' [tronqué]' if s.truncated else ''}" for s in pack.sections
        )
        return "\n".join(lines)

    def save_last_context(self) -> str:
        import json

        pack = self.last_pack
        if pack is None:
            return "ERREUR : aucun ContextPack à sauvegarder."
        target = self.settings.workspace_root / ".agent" / "last_context.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(pack.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return f"ContextPack sauvegardé : {target}"
