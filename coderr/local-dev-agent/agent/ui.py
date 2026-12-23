from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator, Protocol

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from agent.config import get_settings

console = Console()


class Sink(Protocol):
    """Point de sortie des messages de l'agent.

    Le noyau (agent.executor, agent.roles, agent.tools) appelle les fonctions
    `print_*`/`confirm` ci-dessous, qui délèguent au `Sink` actif du thread.
    Par défaut : `ConsoleSink` (rendu Rich pour le CLI). Le noyau HTTP installe
    un sink qui publie des événements, sans jamais toucher à la logique métier.
    """

    def confirm(self, action: str) -> bool: ...
    def markdown(self, text: str) -> None: ...
    def ok(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def action(self, tool: str, detail: str) -> None: ...
    def result(self, text: str) -> None: ...
    def thought(self, text: str) -> None: ...
    def plan(self, steps: list[str]) -> None: ...


class ConsoleSink:
    """Rendu console par défaut (comportement historique du CLI)."""

    def confirm(self, action: str) -> bool:
        if get_settings().auto_confirm:
            console.print(f"[yellow]AUTO_CONFIRM -> {action}[/yellow]")
            return True
        return typer.confirm(f"Exécuter : {action} ?", default=False)

    def markdown(self, text: str) -> None:
        console.print(Markdown(text))

    def ok(self, message: str) -> None:
        console.print(f"[green]{message}[/green]")

    def error(self, message: str) -> None:
        console.print(f"[bold red]Erreur :[/bold red] {message}")

    def action(self, tool: str, detail: str) -> None:
        console.print(
            Panel(detail[:500], title=f"action : {tool}", border_style="yellow", expand=False)
        )

    def result(self, text: str) -> None:
        console.print(Panel(text[:2000], title="résultat", border_style="cyan", expand=False))

    def thought(self, text: str) -> None:
        console.print(f"[dim]THOUGHT : {text}[/dim]")

    def plan(self, steps: list[str]) -> None:
        if not steps:
            return
        body = "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
        console.print(Panel(body, title="PLAN", border_style="magenta", expand=False))


_console_sink = ConsoleSink()
_local = threading.local()


def _active_sink() -> Sink:
    sink = getattr(_local, "sink", None)
    return sink if sink is not None else _console_sink


@contextmanager
def use_sink(sink: Sink) -> Iterator[Sink]:
    """Installe un sink pour le thread courant le temps du bloc `with`."""
    previous = getattr(_local, "sink", None)
    _local.sink = sink
    try:
        yield sink
    finally:
        _local.sink = previous


def confirm(action: str) -> bool:
    """Demande confirmation ; en AUTO_CONFIRM, affiche l'action et continue."""
    return _active_sink().confirm(action)


def print_markdown(text: str) -> None:
    _active_sink().markdown(text)


def print_ok(message: str) -> None:
    _active_sink().ok(message)


def print_error(message: str) -> None:
    _active_sink().error(message)


def print_action(tool: str, detail: str) -> None:
    _active_sink().action(tool, detail)


def print_result(text: str) -> None:
    _active_sink().result(text)


def print_thought(text: str) -> None:
    _active_sink().thought(text)


def print_plan(steps: list[str]) -> None:
    _active_sink().plan(steps)
