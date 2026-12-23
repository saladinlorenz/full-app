from __future__ import annotations

import io
import platform
import shutil
import sys
from pathlib import Path

import httpx
import typer
from rich.table import Table

from agent import checkpoint, planner, rag, ui
from agent.config import get_settings
from agent.executor import Session
from agent.memory import ProjectMemory
from agent.roles import BuildAgent, GeneralAgent, PlanAgent
from agent.roles.router import dispatch
from agent.tools import adb, files, git, shell, tests

app = typer.Typer(add_completion=False, help="Agent de développement local (llama.cpp).")


def _force_utf8() -> None:
    """Force stdout/stderr en UTF-8 (PowerShell 852/437 → "v�rifier" cassé)."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None or not hasattr(stream, "buffer"):
            continue
        encoding = (stream.encoding or "").lower().replace("-", "").replace("_", "")
        if encoding != "utf8":
            setattr(
                sys,
                name,
                io.TextIOWrapper(stream.buffer, encoding="utf-8", errors="replace"),
            )


_force_utf8()

HELP_TEXT = """Commandes du chat :
/add <fichier>      ajouter un fichier au contexte (extraction intelligente)
/context            budget, tokens, fichiers sélectionnés et raisons
/context save       sauvegarder le dernier ContextPack (.agent/last_context.json)
/memory             afficher la mémoire projet (PROJECT.md, DECISIONS.md, TASKS.md)
/docs <question>    chercher dans la documentation indexée
/files              arbre du workspace
/read <chemin>      lire un fichier
/write <chemin>     écrire un fichier (contenu multi-lignes, '.' seul pour finir)
/create <chemin>    créer un fichier
/delete <chemin>    supprimer un fichier (avec confirmation)
/rename <a> <b>     renommer un fichier
/search <texte>     rechercher dans les fichiers
/shell <commande>   commande shell
/cmd <commande>     commande CMD
/powershell <cmd>   commande PowerShell
/git <commande>     commande git
/adb <commande>     commande adb
/test               lancer pytest
/checkpoint [msg]   créer un point de restauration git local (initialise le dépôt si besoin)
/undo               revenir au dernier checkpoint (avec confirmation)
/diff               modifications depuis le dernier checkpoint
/build <tâche>      exécuter avec le Build Agent
/plan <tâche>       génère un plan structuré (lecture seule), sans l'exécuter
/run                exécute étape par étape le dernier plan généré (avec confirmations)
/research <question> recherche en lecture seule (General Agent)
/role               rôle actif et permissions
/doctor             diagnostiquer l'installation
/clear              vider l'historique
/help               cette aide
/exit               quitter"""


def _read_multiline() -> str:
    print("Contenu (une ligne avec '.' seul pour terminer) :")
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line == ".":
            break
        lines.append(line)
    return "\n".join(lines)


def _doctor_checks() -> list[tuple[str, bool, str]]:
    settings = get_settings()
    checks: list[tuple[str, bool, str]] = [
        ("Python >= 3.10", sys.version_info >= (3, 10), platform.python_version()),
        ("Fichier .env", Path(".env").exists(), "copier .env.example vers .env"),
        ("WORKSPACE_ROOT", settings.workspace_root.exists(), str(settings.workspace_root)),
        ("DOCS_ROOT", settings.docs_root.exists(), str(settings.docs_root)),
        ("git installé", shutil.which("git") is not None, shutil.which("git") or "introuvable"),
        ("adb installé", shutil.which("adb") is not None, shutil.which("adb") or "introuvable"),
    ]
    try:
        response = httpx.get(
            f"{settings.llama_base_url}/models",
            headers=settings.llama_headers(),
            timeout=5.0,
        )
        ok = response.status_code == 200
        detail = f"HTTP {response.status_code} — modèle configuré : {settings.llama_model}"
    except httpx.HTTPError as error:
        ok, detail = False, f"serveur injoignable ({settings.llama_base_url}) : {error}"
    checks.append(("llama.cpp", ok, detail))
    return checks


def _show_doctor() -> None:
    table = Table(title="Diagnostic")
    table.add_column("Vérification")
    table.add_column("État")
    table.add_column("Détail")
    all_ok = True
    for name, ok, detail in _doctor_checks():
        all_ok = all_ok and ok
        table.add_row(name, "[green]OK[/green]" if ok else "[red]ÉCHEC[/red]", detail)
    ui.console.print(table)
    if all_ok:
        ui.print_ok("Tout est prêt.")


def _handle_slash(session: Session, line: str) -> bool:
    """Retourne False pour quitter, True sinon."""
    command, _, argument = line.partition(" ")
    argument = argument.strip()
    ctx = session.ctx
    try:
        if command == "/exit":
            return False
        if command == "/help":
            ui.console.print(HELP_TEXT)
        elif command == "/files":
            ui.console.print(files.get_project_tree())
        elif command == "/read":
            ui.console.print(files.read_file(argument))
        elif command in {"/write", "/create"}:
            content = _read_multiline()
            result = files.write_file(argument, content) if command == "/write" else files.create_file(argument, content)
            ui.print_ok(result)
        elif command == "/delete":
            ui.print_ok(files.delete_file(argument))
        elif command == "/rename":
            old, _, new = argument.partition(" ")
            ui.print_ok(files.rename_file(old.strip(), new.strip()))
        elif command == "/search":
            ui.console.print(files.search_in_files(argument))
        elif command == "/add":
            from agent.executor import add_file_to_context

            ui.print_ok(add_file_to_context(ctx, argument))
        elif command == "/context":
            if argument == "save":
                ui.print_ok(ctx.save_last_context())
            else:
                ui.console.print(ctx.stats())
        elif command == "/memory":
            ui.console.print(session.memory.load())
        elif command == "/clear":
            ctx.clear()
            ui.print_ok("Historique vidé.")
        elif command == "/shell":
            ctx.add_user(f"Résultat shell :\n{shell.run_shell(argument)}")
        elif command == "/cmd":
            ctx.add_user(f"Résultat cmd :\n{shell.run_cmd(argument)}")
        elif command == "/powershell":
            ctx.add_user(f"Résultat powershell :\n{shell.run_powershell(argument)}")
        elif command == "/git":
            ctx.add_user(f"Résultat git :\n{git.run_git(argument)}")
        elif command == "/adb":
            ctx.add_user(f"Résultat adb :\n{adb.run_adb(argument)}")
        elif command == "/test":
            result = tests.run_pytest()
            ui.console.print(result)
            ctx.add_user(f"Résultat pytest :\n{result}\n{tests.parse_test_output(result)}")
        elif command == "/checkpoint":
            ui.print_ok(checkpoint.create_checkpoint(argument or "checkpoint manuel", init_if_needed=True))
        elif command == "/undo":
            ui.print_ok(checkpoint.undo())
        elif command == "/diff":
            ui.console.print(checkpoint.diff_since_checkpoint())
        elif command == "/doctor":
            _show_doctor()
        elif command == "/docs":
            results = rag.search_docs(argument)
            if results:
                for name, chunk in results:
                    ui.console.print(f"[cyan]{name}[/cyan]\n{chunk}\n")
            else:
                ui.print_error("Aucun résultat. Lance d'abord : python main.py index-docs")
        elif command == "/build":
            BuildAgent().run(argument)
        elif command == "/plan":
            doc = planner.generate_plan(argument)
            session.last_plan = doc
            ui.print_markdown(doc.to_markdown())
            ui.print_ok("Plan généré (non exécuté). Utilise /run pour l'exécuter étape par étape.")
        elif command == "/run":
            if session.last_plan is None:
                ui.print_error("Aucun plan à exécuter ; lance d'abord /plan <tâche>.")
            else:
                ui.print_ok(planner.execute_plan(session.last_plan, role=session.role))
        elif command == "/research":
            ui.print_markdown(GeneralAgent().run(argument))
        elif command == "/role":
            role = session.role
            if role is None:
                ui.console.print("Rôle actif : aucun (tous les outils autorisés).")
            else:
                ui.console.print(role.permissions_text())
        else:
            ui.print_error(f"Commande inconnue : {command}\n{HELP_TEXT}")
    except Exception as error:
        ui.print_error(str(error))
    return True


@app.command()
def chat() -> None:
    """Conversation interactive avec l'agent (rôle Build par défaut)."""
    session = Session(role=BuildAgent())
    ui.print_ok(f"Agent prêt. Workspace : {session.settings.workspace_root}")
    ui.console.print(HELP_TEXT)
    while True:
        try:
            line = ui.console.input("[bold cyan]> [/bold cyan]").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        try:
            if line.startswith("/"):
                if not _handle_slash(session, line):
                    break
            else:
                session.send(line)
        except KeyboardInterrupt:
            ui.print_error("Interrompu (Ctrl+C). Le projet n'est pas modifié.")
        except Exception as error:
            ui.print_error(str(error))
    ui.print_ok("Au revoir.")


@app.command()
def ask(question: str) -> None:
    """Pose une question simple, sans interaction."""
    Session().send(question)


@app.command()
def run(demande: str) -> None:
    """Mode agent avec routeur de rôles : choisit Build, Plan+Build ou General."""
    dispatch(demande)


@app.command()
def build(demande: str) -> None:
    """Force le Build Agent : ANALYSE -> PLAN -> EXÉCUTION -> VÉRIFICATION."""
    BuildAgent().run(demande)


@app.command()
def plan(demande: str) -> None:
    """Plan Agent (lecture seule) : ANALYSE, FICHIERS, PLAN, RISQUES, TESTS."""
    ui.print_markdown(PlanAgent().run(demande))


@app.command()
def research(question: str) -> None:
    """General Agent (lecture seule) : recherche et analyse courtes."""
    ui.print_markdown(GeneralAgent().run(question))


@app.command("index-docs")
def index_docs_command() -> None:
    """Indexe les fichiers de DOCS_ROOT dans la base RAG locale."""
    ui.print_ok(rag.index_docs())


@app.command("search-docs")
def search_docs_command(question: str) -> None:
    """Recherche dans la documentation indexée."""
    results = rag.search_docs(question)
    if not results:
        ui.print_error("Aucun résultat. Vérifie que l'index existe : python main.py index-docs")
        raise typer.Exit(code=1)
    for name, chunk in results:
        ui.console.print(f"[cyan]{name}[/cyan]\n{chunk}\n")


@app.command("files")
def files_command() -> None:
    """Affiche l'arbre du workspace."""
    ui.console.print(files.get_project_tree())


@app.command()
def config() -> None:
    """Affiche la configuration active."""
    settings = get_settings()
    table = Table(title="Configuration")
    table.add_column("Paramètre")
    table.add_column("Valeur")
    for name, value in settings.model_dump().items():
        if name in {"llama_api_key", "llama_pin"}:
            value = "***" if value else "(non défini)"
        table.add_row(name, str(value))
    ui.console.print(table)


@app.command()
def doctor() -> None:
    """Diagnostique l'installation (serveur, chemins, outils)."""
    _show_doctor()


@app.command()
def serve() -> None:
    """Démarre l'API HTTP locale (127.0.0.1:8787) et l'interface web."""
    from agent.interfaces.http_app import HOST, PORT
    from agent.interfaces.http_app import serve as _serve

    ui.print_ok(f"API locale sur http://{HOST}:{PORT} — Ctrl+C pour arrêter.")
    _serve()


if __name__ == "__main__":
    app()
