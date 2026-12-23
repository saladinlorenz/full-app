# -*- coding: utf-8 -*-
"""idem — idempotence des tâches à effets secondaires (P0 reprise sans dup).

Problème traité : si la gateway perd la connexion en plein rendu (ou crash
entre l'exécution et la validation), le cycle suivant RELANCE la tâche —
et sans garde, on fabrique deux vidéos / deux publications / deux éditions
aider pour une seule intention.

Mécanisme (par le code, pas par la discipline du prompt) :
  * clé = sha1(namespace mission:tâche + outil + args triés) ;
  * DONE   -> le résultat mémorisé est renvoyé, l'effet n'est PAS rejoué ;
  * RUNNING-> un HEARTBEAT est écrit toutes les 30 s par le worker. Tant que
              le heartbeat est frais, un second appel est refusé (anti-doublon).
              Sans heartbeat depuis ORPHAN_AFTER (15 min), la ligne est un
              orphelin de crash -> on relance. Ce n'est plus un âge fixe : un
              rendu légitime de 7 h continue de battre et n'est jamais rejoué ;
  * échec  -> la ligne est effacée, la tâche peut être réessayée normalement ;
  * timeout/annulation -> la ligne RESTE (résultat inconnu, at-most-once) et
              devient orpheline après ORPHAN_AFTER, jamais un doublon immédiat.
Seuls les outils à EFFETS sont gardés ; les lectures restent libres.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict

DB_PATH = Path(__file__).resolve().parent.parent.parent / "gateway" / "idem.db"

# Un worker vivant rafraîchit `updated` toutes les 30 s (thread séparé : même
# si la boucle asyncio est bloquée par un rendu synchrone, le battement continue).
HEARTBEAT_SECONDS = 30.0
# Silence toléré avant de considérer un RUNNING comme orphelin de crash
# (30 battements manqués). Ne dépend plus de la durée réelle du travail.
ORPHAN_AFTER = 15.0 * 60.0
# Conservé pour compatibilité de lecture (anciens scripts/tests) : l'âge d'un
# RUNNING n'est plus le critère, seul le heartbeat compte.
REDONE_AFTER = ORPHAN_AFTER

SIDE_EFFECT_TOOLS = {
    "video_render", "video_faceless", "video_project_save", "video_create_project",
    "video_write_composition", "aider_edit", "code_agent", "code_write_file",
    "code_run", "taskflow", "deep_research", "pdf_ocr", "pdf_replace_text",
    "pdf_merge", "pdf_export", "social_schedule", "montage", "video_tts",
}


def _db() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.execute("CREATE TABLE IF NOT EXISTS idem(key TEXT PRIMARY KEY, tool TEXT,"
              " ns TEXT, status TEXT, result TEXT, created REAL, updated REAL)")
    return c


def key_for(namespace: str, tool: str, args: Dict[str, Any]) -> str:
    blob = json.dumps({"ns": namespace, "tool": tool,
                       "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def reap_orphans() -> int:
    """Appelé au DÉMARRAGE de la gateway : à cet instant rien ne tourne, donc
    tout RUNNING en base est un orphelin de crash. On les efface pour que les
    tâches reprennent normalement (au lieu de rester bloquées derrière
    l'anti-doublon pendant des heures)."""
    with closing(_db()) as c, c:
        n = c.execute("DELETE FROM idem WHERE status='RUNNING'").rowcount
    return int(n or 0)


class _Heartbeat:
    """Thread dédié : rafraîchit `updated` tant que l'effet s'exécute.

    Un thread (et pas une tâche asyncio) parce que certains outils à effet
    rendent la main bloquante (rendu Remotion, édition aider) : la boucle
    d'événements ne tourne plus, mais le thread continue de battre."""

    def __init__(self, key: str) -> None:
        self.key = key
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="idem-heartbeat",
                                        daemon=True)
        self._error: str = ""

    def start(self) -> "_Heartbeat":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(HEARTBEAT_SECONDS):
            try:
                with closing(_db()) as c, c:
                    c.execute("UPDATE idem SET updated=? WHERE key=? AND status='RUNNING'",
                              (time.time(), self.key))
            except Exception as exc:  # noqa: BLE001 — le heartbeat ne casse jamais l'effet
                self._error = f"{type(exc).__name__}: {exc}"

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)


async def guarded(namespace: str, tool: str, args: Dict[str, Any],
                  fn: Callable[[], Awaitable[str]], *,
                  force: bool = False) -> str:
    """Exécute fn() avec garantie d'au-plus-une-réussite par (ns, tool, args)."""
    if tool not in SIDE_EFFECT_TOOLS or force:
        return await fn()
    key = key_for(namespace, tool, args)
    now = time.time()
    with closing(_db()) as c, c:
        row = c.execute("SELECT status, result, updated FROM idem WHERE key=?", (key,)).fetchone()
        if row:
            status, result, updated = row
            if status == "DONE":
                return f"[rejeu-idempotent] {result}"
            if status == "RUNNING":
                age = max(0.0, now - float(updated or 0))
                if age < ORPHAN_AFTER:
                    return ("Refusé (anti-doublon): cet appel est déjà en cours d'exécution "
                            f"pour cette tâche (heartbeat il y a {int(age)} s) — ne pas "
                            "relancer, attendre ou changer d'approche.")
                # Aucun heartbeat depuis ORPHAN_AFTER -> crash : on rejoue.
            # RUNNING orphelin ou ERROR résiduel -> on rejoue proprement
            c.execute("DELETE FROM idem WHERE key=?", (key,))
        c.execute("INSERT INTO idem(key,tool,ns,status,created,updated) VALUES(?,?,?,?,?,?)",
                  (key, tool, namespace, "RUNNING", now, now))
    hb = _Heartbeat(key).start()
    try:
        out = await fn()
    except asyncio.CancelledError:
        # Timeout ou arrêt : l'effet a peut-être EU LIEU. On garde la ligne
        # RUNNING (le heartbeat s'arrête) : au pire elle devient orpheline et
        # sera reprise après ORPHAN_AFTER ; au mieux on évite un doublon.
        raise
    except BaseException:
        hb.stop()
        with closing(_db()) as c, c:
            c.execute("DELETE FROM idem WHERE key=?", (key,))
        raise
    finally:
        hb.stop()
    failed = out.startswith("Erreur") or out.startswith("Refusé")
    with closing(_db()) as c, c:
        if failed:
            c.execute("DELETE FROM idem WHERE key=?", (key,))
        else:
            c.execute("UPDATE idem SET status='DONE', result=?, updated=? WHERE key=?",
                      (out[:4000], time.time(), key))
    return out
