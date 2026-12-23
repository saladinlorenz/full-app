from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent import checkpoint, ui
from agent.config import Settings, get_settings
from agent.context import ContextManager, smart_extract
from agent.context_engine import compress_tool_output
from agent.llm import LlamaClient
from agent.memory import ProjectMemory
from agent.tools import TOOLS, execute_tool, files, python

if TYPE_CHECKING:
    from agent.roles.base import Role

MAX_STEPS = 8

# Outils sensibles : toute exécution en mode plan-then-execute doit passer par
# une confirmation utilisateur (shell, git, adb, écriture et suppression de
# fichiers). Les outils de lecture et les tests ne sont pas concernés.
SENSITIVE_TOOLS = frozenset({
    # écriture / suppression de fichiers
    "write_file", "create_file", "append_file", "str_replace", "rename_file", "delete_file",
    # shell
    "run_cmd", "run_shell", "run_powershell", "run_python_file", "run_pip", "run_script",
    # git
    "git_status", "git_init", "git_add_all", "git_commit", "git_diff", "git_log", "run_git",
    # adb
    "adb_devices", "adb_shell", "adb_push", "adb_pull", "adb_install", "adb_logcat", "run_adb",
})

# Les petits modèles inventent souvent les noms d'arguments ("workspace", "file",
# "cmd"...). Ces alias alignent leurs formulations sur les signatures réelles.
ARG_ALIASES: dict[str, dict[str, str]] = {
    "list_files": {
        "workspace": "path", "dir": "path", "directory": "path", "folder": "path",
        "dossier": "path", "chemin": "path", "repertoire": "path", "root": "path",
    },
    "read_file": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "nom": "path", "chemin": "path", "fichier": "path",
    },
    "write_file": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "chemin": "path", "fichier": "path",
        "text": "content", "contenu": "content", "texte": "content",
        "data": "content", "donnees": "content", "new_content": "content",
    },
    "create_file": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "chemin": "path", "fichier": "path",
        "text": "content", "contenu": "content", "texte": "content",
        "data": "content", "donnees": "content", "new_content": "content",
    },
    "append_file": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "chemin": "path", "fichier": "path",
        "text": "content", "contenu": "content", "texte": "content",
        "data": "content", "donnees": "content", "new_content": "content",
    },
    "str_replace": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "chemin": "path", "fichier": "path",
        "old": "old_text", "old_string": "old_text", "search": "old_text",
        "find": "old_text", "ancien": "old_text", "texte": "old_text",
        "extrait": "old_text", "recherche": "old_text",
        "new": "new_text", "new_string": "new_text", "replace": "new_text",
        "replacement": "new_text", "nouveau": "new_text", "remplacement": "new_text",
    },
    "delete_file": {
        "file": "path", "filename": "path", "filepath": "path", "file_path": "path",
        "chemin": "path", "fichier": "path",
    },
    "rename_file": {
        "old": "old_path", "source": "old_path", "src": "old_path", "from": "old_path",
        "chemin_source": "old_path", "fichier_source": "old_path",
        "new": "new_path", "destination": "new_path", "dest": "new_path", "to": "new_path",
        "target": "new_path", "cible": "new_path",
    },
    "search_in_files": {
        "workspace": "path", "dir": "path", "directory": "path", "folder": "path",
        "dossier": "path", "chemin": "path",
        "pattern": "query", "motif": "query", "texte": "query", "recherche": "query",
        "requete": "query", "needle": "query",
    },
    "run_python_file": {
        "file": "path", "filename": "path", "script": "path", "chemin": "path", "fichier": "path",
    },
    "run_script": {
        "file": "path", "filename": "path", "script": "path", "chemin": "path", "fichier": "path",
    },
    "run_specific_test": {
        "file": "path", "filename": "path", "test": "path", "test_path": "path",
        "chemin": "path", "fichier": "path",
    },
    "run_cmd": {"cmd": "command", "commande": "command", "shell_command": "command"},
    "run_powershell": {"cmd": "command", "commande": "command", "powershell": "command"},
    "run_shell": {"cmd": "command", "commande": "command", "shell_command": "command"},
    "run_pip": {"cmd": "command", "commande": "command", "args": "command"},
    "run_git": {"cmd": "command", "commande": "command", "git_command": "command"},
    "run_adb": {"cmd": "command", "commande": "command", "adb_command": "command"},
    "adb_shell": {"cmd": "command", "commande": "command", "shell_command": "command"},
    "git_commit": {"msg": "message", "-m": "message", "commit_message": "message"},
    "parse_test_output": {
        "result": "output", "results": "output", "stdout": "output", "log": "output",
        "logs": "output", "test_output": "output", "sortie": "output",
    },
    "list_failing_tests": {
        "result": "output", "results": "output", "stdout": "output", "log": "output",
        "logs": "output", "test_output": "output", "sortie": "output",
    },
    "adb_push": {
        "src": "local", "source": "local", "local_path": "local", "fichier": "local",
        "dest": "remote", "destination": "remote", "remote_path": "remote", "chemin": "remote",
    },
    "adb_pull": {
        "device": "remote", "device_path": "remote", "src": "remote", "source": "remote",
        "dest": "local", "destination": "local", "local_path": "local",
    },
    "adb_install": {"apk": "apk_path", "path": "apk_path", "file": "apk_path", "fichier": "apk_path"},
    "adb_logcat": {"n": "limit", "count": "limit", "lines": "limit", "max": "limit", "max_lines": "limit"},
    "get_project_tree": {"depth": "max_depth", "niveau": "max_depth", "profondeur": "max_depth"},
}


def normalize_args(tool: str, args: dict) -> dict:
    """Traduit les alias d'arguments du modèle vers les noms réels de l'outil."""
    aliases = ARG_ALIASES.get(tool, {})
    fixed: dict = {}
    for key, value in args.items():
        canonical = aliases.get(key, key)
        if canonical in fixed and canonical != key:
            continue  # ne pas écraser une valeur déjà fournie sous le nom canonique
        fixed[canonical] = value
    return fixed


SYSTEM_PROMPT = f"""Tu es un agent de développement local. Tu travailles dans un dossier workspace.
Réponds en français, toujours avec ce format strict :

THOUGHT:
une ou deux lignes de réflexion

PLAN:
1. étape courte
2. étape courte

ACTION:
{{"tool": "nom_outil", "args": {{"cle": "valeur"}}}}

FINAL:
réponse finale courte

Règles :
- Une seule ACTION par réponse. Attends le résultat avant l'action suivante.
- Si tu n'as rien à exécuter, omets THOUGHT/PLAN/ACTION et écris seulement FINAL.
- Les chemins sont toujours relatifs au workspace.
- Pour toute PETITE modification d'un fichier existant, utilise str_replace : ne régénère
  PAS tout le fichier. Fournis un old_text exact et unique (assez de lignes de contexte pour
  lever toute ambiguïté). N'utilise write_file que pour créer un fichier ou réécrire
  volontairement un fichier entier.
- Après une erreur, analyse le résultat reçu, corrige le fichier, puis relance les tests.
- Mémoire projet : PROJECT.md / DECISIONS.md / TASKS.md te sont relus au démarrage de la tâche.
  Utilise record_decision UNIQUEMENT pour un choix durable (architecture, stack, convention) :
  raison claire et alternatives rejetées. L'état courant, les erreurs et les résumés vont
  dans TASKS.md et sont mis à jour automatiquement — ne les écris jamais dans DECISIONS.md.
  N'écris jamais de secret, token ou mot de passe dans ces fichiers.
- Outils disponibles : {", ".join(sorted(TOOLS))}.

IMPORTANT — noms d'arguments EXACTS, jamais inventés :
- list_files accepte uniquement l'argument "path".
  Exemple correct :
  ACTION:
  {{"tool": "list_files", "args": {{"path": "."}}}}
- read_file, write_file, create_file, append_file, delete_file : "path" (+ "content" pour écrire).
- str_replace : "path", "old_text" (extrait exact et unique) et "new_text" (vide pour supprimer).
  Exemple correct :
  ACTION:
  {{"tool": "str_replace", "args": {{"path": "app.py", "old_text": "a = 1", "new_text": "a = 2"}}}}
- search_in_files : "query" et "path".
- run_shell, run_cmd, run_powershell, run_pip, run_git, run_adb, adb_shell : "command".
- git_commit : "message".
N'utilise JAMAIS "workspace", "dir", "folder", "file", "cmd" ou "filename" comme nom d'argument."""

_MARKER = r"(?:THOUGHT|PLAN|ACTION|FINAL)\s*:"


@dataclass
class ParsedResponse:
    thought: str = ""
    plan: list[str] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    final: str = ""
    errors: list[str] = field(default_factory=list)


def _section(text: str, marker: str) -> str:
    match = re.search(rf"{marker}\s*:?\s*(.*?)(?=\n\s*{_MARKER}|\Z)", text, re.DOTALL)
    if not match:
        return ""
    return match.group(1).replace("```json", "").replace("```", "").strip()


def _extract_json_objects(text: str) -> list[str]:
    """Récupère les objets JSON équilibrés, même entourés de bruit ou de backticks."""
    objects: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for i, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = i
            depth += 1
        elif char == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    objects.append(text[start : i + 1])
    return objects


def _repair_truncated_json(text: str) -> str | None:
    """Referme un objet JSON tronqué (accolades/guillemets manquants)."""
    start = text.find("{")
    if start < 0:
        return None
    raw = text[start:].strip()
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in raw:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            stack.append("}")
        elif char == "[":
            stack.append("]")
        elif char in "}]":
            if stack and stack[-1] == char:
                stack.pop()
    if in_string:
        raw += '"'
    raw += "".join(reversed(stack))
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        return None
    return raw


def parse_response(text: str) -> ParsedResponse:
    """Parser tolérant : backticks, espaces et retours à la ligne superflus acceptés."""
    parsed = ParsedResponse()
    parsed.thought = _section(text, "THOUGHT")
    parsed.final = _section(text, "FINAL")
    plan_text = _section(text, "PLAN")
    for line in plan_text.splitlines():
        step = re.sub(r"^\s*(?:\d+[.)]|[-*])\s*", "", line).strip()
        if step:
            parsed.plan.append(step)
    parsed.plan = parsed.plan[:8]
    for match in re.finditer(
        r"ACTION\s*:?(.*?)(?=\n\s*(?:THOUGHT|PLAN|FINAL|ACTION)\s*:|\Z)", text, re.DOTALL
    ):
        segment = match.group(1).replace("```json", "").replace("```", "")
        candidates = _extract_json_objects(segment)
        if not candidates:
            repaired = _repair_truncated_json(segment)
            if repaired:
                candidates = [repaired]
            else:
                if segment.strip():
                    parsed.errors.append(f"JSON invalide dans ACTION : {segment.strip()[:200]}")
                continue
        for candidate in candidates:
            try:
                action = json.loads(candidate)
            except json.JSONDecodeError as error:
                parsed.errors.append(
                    f"JSON invalide dans ACTION : {error} — bloc ignoré, non exécuté."
                )
                continue
            if isinstance(action, list):
                parsed.actions.extend(item for item in action if isinstance(item, dict))
            elif isinstance(action, dict) and "tool" in action:
                parsed.actions.append(action)
            else:
                parsed.errors.append(f"ACTION invalide ({candidate[:100]}), ignorée.")
    return parsed


def _process_actions(
    parsed: ParsedResponse,
    ctx: ContextManager | None = None,
    role: Role | None = None,
    confirm_sensitive: bool = False,
) -> list[str]:
    """Exécute les actions valides (filtrées par le rôle le cas échéant),
    affiche chaque action, retourne les résultats compressés pour le contexte.

    Si `confirm_sensitive` est vrai, chaque outil sensible (shell, git, adb,
    écriture/suppression de fichiers) attend une confirmation utilisateur ; un
    refus n'exécute jamais l'action et le dit au modèle.
    """
    feedback: list[str] = []
    write_tools = {"write_file", "create_file", "append_file", "str_replace", "rename_file", "delete_file"}
    for action in parsed.actions:
        tool = action.get("tool")
        args = action.get("args", {})
        if not isinstance(tool, str) or not isinstance(args, dict):
            message = f"ERREUR : ACTION malformée (tool ou args invalide) : {action}"
            ui.print_error(message)
            feedback.append(message)
            continue
        ui.print_action(tool, json.dumps(args, ensure_ascii=False))
        args = normalize_args(tool, args)
        if confirm_sensitive and tool in SENSITIVE_TOOLS:
            if not ui.confirm(f"{tool} : {json.dumps(args, ensure_ascii=False)[:200]}"):
                message = f"{tool} -> action refusée par l'utilisateur (non exécutée)."
                ui.print_error(message)
                feedback.append(message)
                continue
        if tool in checkpoint.CHECKPOINT_TOOLS:
            note = checkpoint.before_change(f"avant {tool}")
            if note:
                ui.print_error(note) if note.startswith("ERREUR") else ui.print_ok(note)
        result = role.execute(tool, args) if role is not None else execute_tool(tool, args)
        ui.print_result(result)
        if ctx is not None and tool in write_tools and isinstance(args.get("path"), str):
            ctx.current_file = args["path"]
        feedback.append(f"{tool} -> {compress_tool_output(result)}")
    for error in parsed.errors:
        ui.print_error(error)
        feedback.append(error)
    return feedback


class Session:
    """Session de conversation avec exécution d'actions."""

    def __init__(self, role: Role | None = None) -> None:
        self.settings: Settings = get_settings()
        self.llm = LlamaClient(self.settings)
        self.memory = ProjectMemory(self.settings.workspace_root)
        self.role = role
        self.ctx = ContextManager(self.settings)
        self.ctx.set_system(SYSTEM_PROMPT)
        self.last_plan = None

    def send(self, text: str) -> str:
        self.ctx.set_task(text)
        self.ctx.add_user(text)
        self.ctx.summarize(self.llm)
        with ui.console.status("Le modèle réfléchit..."):
            answer = self.llm.chat(self.ctx.to_messages())
        parsed = parse_response(answer)
        self.ctx.add_assistant(answer)
        if parsed.thought:
            ui.print_thought(parsed.thought)
        if parsed.plan:
            self.ctx.plan = parsed.plan
        ui.print_plan(parsed.plan)
        if parsed.final:
            ui.print_markdown(parsed.final)
        feedback = _process_actions(parsed, self.ctx, self.role)
        if feedback:
            self.ctx.add_user("RÉSULTATS DES ACTIONS :\n" + "\n".join(feedback))
        if parsed.actions:
            used = [
                str(action.get("tool"))
                for action in parsed.actions
                if isinstance(action.get("tool"), str)
            ]
            failed = any("ERREUR" in item for item in feedback)
            self.memory.record_step(", ".join(used), ok=not failed)
        return parsed.final or answer


def run_task(
    request: str,
    role: Role | None = None,
    pre_plan: str = "",
    ctx: ContextManager | None = None,
    llm: LlamaClient | None = None,
) -> str:
    """Cycle complet : ANALYSE -> PLAN -> EXÉCUTION -> VÉRIFICATION.

    La mémoire projet (PROJECT.md, DECISIONS.md, TASKS.md) est lue au
    démarrage de la tâche et TASKS.md est mis à jour après chaque étape.
    `ctx` permet au noyau (agent.core) de réutiliser le contexte d'une session
    afin que get_context() reflète la tâche qui vient d'être exécutée.
    `llm` permet au noyau de réutiliser son client (modèle déjà sélectionné).
    """
    settings = get_settings()
    llm = llm or LlamaClient(settings)
    memory = ProjectMemory(settings.workspace_root)
    if ctx is None:
        ctx = ContextManager(settings)
        ctx.set_system(SYSTEM_PROMPT)

    ui.print_ok(f"Tâche : {request}")
    ctx.set_task(request)
    # Lecture automatique de la mémoire au démarrage + TASKS.md remis à jour.
    memory_excerpt = memory.start_task(request)
    blocks = [
        f"Mémoire projet (PROJECT.md, DECISIONS.md, TASKS.md) :\n{memory_excerpt[:1600]}",
        f"Arbre du workspace :\n{files.get_project_tree(max_depth=2)[:1500]}",
        f"Analyse : {python.detect_python_project()}",
    ]
    if pre_plan:
        blocks.append(f"Plan préalable validé :\n{pre_plan[:1500]}")
    ctx.add_user("\n\n".join(blocks) + f"\n\nTâche : {request}")

    plan_confirmed = settings.auto_confirm
    errors_seen: list[str] = []
    final_text = ""

    for step in range(MAX_STEPS):
        with ui.console.status(f"Étape {step + 1}/{MAX_STEPS} : le modèle réfléchit..."):
            answer = llm.chat(ctx.to_messages())
        parsed = parse_response(answer)
        if parsed.thought:
            ui.print_thought(parsed.thought)
        if parsed.plan:
            ctx.plan = parsed.plan
        ui.print_plan(parsed.plan)
        if parsed.final:
            ui.print_markdown(parsed.final)
            final_text = parsed.final
        if not parsed.actions:
            if parsed.errors:
                # Réponse tronquée ou JSON invalide : ne pas clore la tâche en
                # prétendant qu'elle est finie. On renvoie l'erreur au modèle.
                for error in parsed.errors:
                    ui.print_error(error)
                errors_seen.extend(parsed.errors)
                ctx.add_assistant(answer)
                ctx.add_user(
                    "ERREUR DE FORMAT : l'ACTION n'était pas un JSON complet. "
                    "Réécris-la avec un contenu plus court (fichier < 40 lignes) "
                    "et ferme bien les accolades. Une seule ACTION.")
                continue
            if not parsed.final:
                ui.print_markdown(answer)
                final_text = answer
            ctx.add_assistant(answer)
            break
        if not plan_confirmed:
            if not ui.confirm("Exécuter ce plan ?"):
                ui.print_ok("Tâche annulée par l'utilisateur.")
                memory.finish_task("Annulé par l'utilisateur avant exécution.", ok=False)
                return "Annulé."
            plan_confirmed = True
        feedback = _process_actions(parsed, ctx, role)
        new_errors = [
            item for item in feedback if ("ERREUR" in item or "FAILED" in item or "Traceback" in item)
        ]
        for error in new_errors:
            ctx.add_error(error)
        errors_seen.extend(new_errors)
        used = [
            str(action.get("tool"))
            for action in parsed.actions
            if isinstance(action.get("tool"), str)
        ]
        memory.record_step(f"étape {step + 1}/{MAX_STEPS} — {', '.join(used)}", ok=not new_errors)
        ctx.add_assistant(answer)
        ctx.add_user("RÉSULTATS DES ACTIONS :\n" + "\n".join(feedback))
        ctx.summarize(llm)
    else:
        final_text = final_text or f"Limite de {MAX_STEPS} étapes atteinte."
        ui.print_error(final_text)

    if errors_seen:
        memory.update_section("Erreurs récentes", "\n".join(errors_seen[-5:])[:800])
    memory.finish_task(final_text or "Tâche terminée sans résumé final.")
    ui.console.rule("[green]Résumé final[/green]")
    ui.print_markdown(final_text or "Tâche terminée.")
    return final_text


def add_file_to_context(ctx: ContextManager, path: str) -> str:
    """Injecte un fichier dans le contexte de façon économe (extraction intelligente)."""
    from agent.tools import files as files_tools

    content = files_tools.read_file(path)
    if content.startswith("ERREUR"):
        return content
    ctx.current_file = path
    ctx.add_user(f"Contenu du fichier {path} :\n```\n{smart_extract(content, 3000)}\n```")
    return f"{path} ajouté au contexte (fichier principal)."
