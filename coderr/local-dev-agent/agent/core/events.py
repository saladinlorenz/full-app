"""Événements émis par le noyau agent.

Le noyau ne connaît aucune interface : il publie des événements sur un bus.
Les interfaces (CLI, HTTP, futur desktop) s'abonnent au bus ou le consultent
pour rendre compte de ce qui se passe.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# Types d'événements (chaînes stables, consommées par les interfaces).
THOUGHT = "thought"
PLAN = "plan"
ACTION = "action"
RESULT = "result"
MARKDOWN = "markdown"
OK = "ok"
ERROR = "error"
CONFIRM_REQUIRED = "confirm_required"
CONFIRM_RESOLVED = "confirm_resolved"
STATUS = "status"
DONE = "done"


class TaskCancelled(Exception):
    """Levée dans le noyau lorsqu'une tâche est annulée en cours d'exécution."""


@dataclass
class Event:
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "data": self.data, "ts": self.ts}


Subscriber = Callable[[Event], None]


class EventBus:
    """Collecte thread-safe des événements + notification d'abonnés."""

    def __init__(self, maxlen: int = 500) -> None:
        self._events: list[Event] = []
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()
        self._maxlen = maxlen

    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def emit(self, event: Event) -> None:
        with self._lock:
            self._events.append(event)
            if len(self._events) > self._maxlen:
                del self._events[: len(self._events) - self._maxlen]
            subscribers = list(self._subscribers)
        for callback in subscribers:
            callback(event)

    def events(self, since: int = 0) -> list[Event]:
        with self._lock:
            return list(self._events[since:])

    def count(self) -> int:
        with self._lock:
            return len(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
