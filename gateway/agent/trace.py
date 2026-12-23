# -*- coding: utf-8 -*-
"""Identifiant de corrélation partagé par le portail, le chef et le studio."""
from __future__ import annotations

import contextvars
import time
import uuid
from typing import Any, Dict

_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")
_started: contextvars.ContextVar[float] = contextvars.ContextVar("trace_started", default=0.0)


def ensure(value: Any = "") -> str:
    current = str(value or _trace_id.get() or "").strip()
    if not current:
        current = "tr_" + uuid.uuid4().hex[:16]
    _trace_id.set(current[:96])
    if not _started.get():
        _started.set(time.time())
    return current[:96]


def current() -> str:
    return str(_trace_id.get() or "")


def metadata(extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
    out = dict(extra or {})
    out.setdefault("trace_id", ensure())
    out.setdefault("trace_started", _started.get() or time.time())
    return out

