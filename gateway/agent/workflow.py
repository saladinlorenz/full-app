# -*- coding: utf-8 -*-
"""Moteur de workflow générique, persistant et reprenable.

Un plan du planificateur (`planner.plan`) est un graphe de petites tâches :
séquences, parallélisme, conditions, dépendances, boucles de réessai, délais,
repli, transfert de fichiers et de données entre étapes.

Tout est persisté dans SQLite (`gateway/workflows.db`) : un redémarrage de la
gateway ne perd ni le plan ni les résultats déjà obtenus. Une étape terminée
n'est jamais rejouée ; une étape interrompue peut être reprise explicitement
(`resume`), ce qui évite de rejouer des effets de bord sans décision humaine.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "gateway" / "workflows.db"

TERMINAL = ("completed", "failed", "skipped", "cancelled", "blocked", "interrupted")
FAIL_PREFIXES = ("erreur", "refusé", "refuse", "error", "échec", "echec", "impossible")
_ARTIFACT_RE = re.compile(
    r"((?:[A-Za-z]:[\\/]|/)?[^\s\"'<>|]+?\.(?:pdf|docx|xlsx|pptx|png|jpe?g|webp|gif|"
    r"mp4|mov|mp3|wav|m4a|json|txt|md|py|js|ts|html|css|zip|csv))", re.I)
_STEP_REF = re.compile(r"\$steps\.([A-Za-z0-9_]+)\.(output|project|result)|"
                       r"\{\{\s*steps\.([A-Za-z0-9_]+)\.(output|project|result)\s*\}\}")
_INPUT_REF = re.compile(r"\$(?:input|workflow)\.([A-Za-z0-9_]+)")
_progress_sink: ContextVar[Optional[Callable[[Dict[str, Any]], None]]] = ContextVar(
    "workflow_progress_sink", default=None
)


def report_workflow_progress(**details: Any) -> None:
    sink = _progress_sink.get()
    if sink is not None:
        sink(details)


def get_progress_sink() -> Optional[Callable[[Dict[str, Any]], None]]:
    """Sink de progression courant (à retransmettre dans un outil long)."""
    return _progress_sink.get()


def push_progress_sink(sink: Callable[[Dict[str, Any]], None]) -> Any:
    """Pose un sink de progression imbriqué (ex. vidéo multi-chapitres).

    Rend un jeton à passer à ``pop_progress_sink`` dans un ``finally``.
    """
    return _progress_sink.set(sink)


def pop_progress_sink(token: Any) -> None:
    _progress_sink.reset(token)


def _active_phase(details: Dict[str, Any]) -> str:
    return next((stage.get("label") or stage.get("id") or ""
                 for stage in details.get("stages", []) if stage.get("status") == "running"), "")


def _now() -> float:
    return time.time()


def is_failure(output: Any) -> bool:
    if output is None or output is False:
        return True
    if isinstance(output, dict):
        return output.get("ok") is False
    if isinstance(output, str):
        try:
            parsed = json.loads(output)
        except (ValueError, RecursionError):
            pass
        else:
            # Only the result envelope declares success/failure. An optional
            # sub-operation may fail while the requested deliverable succeeds.
            if not isinstance(parsed, str):
                return is_failure(parsed)
    text = str(output).strip().lower()
    if not text:
        return True
    if text.startswith(FAIL_PREFIXES):
        return True
    if '"ok": false' in text or '"ok":false' in text:
        return True
    return False


def _normalize_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the dependency graph before persisting or executing any step."""
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        raise ValueError("plan invalide : steps doit être une liste")
    if not plan["steps"]:
        raise ValueError("plan sans étapes")
    steps = []
    ids = set()
    for index, raw in enumerate(plan["steps"], 1):
        if not isinstance(raw, dict):
            raise ValueError("étape invalide : objet attendu")
        step = dict(raw)
        sid = str(step.get("id") or f"s{index}")
        if sid in ids:
            raise ValueError(f"identifiant d'étape dupliqué : {sid}")
        if not isinstance(step.get("tool"), str) or not step["tool"].strip():
            raise ValueError(f"outil manquant pour l'étape {sid}")
        if step.get("args") is not None and not isinstance(step["args"], dict):
            raise ValueError(f"arguments invalides pour l'étape {sid}")
        deps = step.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            raise ValueError(f"dépendances invalides pour l'étape {sid}")
        step.update(id=sid, depends_on=list(dict.fromkeys(deps)))
        ids.add(sid)
        steps.append(step)
    children = {sid: [] for sid in ids}
    indegree = {}
    for step in steps:
        sid = step["id"]
        indegree[sid] = len(step["depends_on"])
        for dep in step["depends_on"]:
            if dep not in ids:
                raise ValueError(f"dépendance inconnue : {sid} → {dep}")
            children[dep].append(sid)
    ready = deque(sid for sid, count in indegree.items() if count == 0)
    visited = 0
    while ready:
        visited += 1
        for child in children[ready.popleft()]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if visited != len(steps):
        raise ValueError("cycle dans les dépendances du plan")
    return {**plan, "steps": steps}


def extract_artifacts(text: str) -> List[str]:
    text = str(text or "")

    def strings(value: Any):
        if isinstance(value, str):
            yield value
        elif isinstance(value, (dict, list)):
            for child in value.values() if isinstance(value, dict) else value:
                yield from strings(child)

    try:
        structured = text.split("\n", 1)[1] if text.startswith("[repli ") else text
        candidates = list(strings(json.loads(structured)))
    except (ValueError, IndexError, RecursionError):
        candidates = []
    candidates.extend(match.group(1) for match in _ARTIFACT_RE.finditer(text))
    out: List[str] = []
    for candidate in candidates:
        raw = candidate.strip(" \t\r\n.,;:)")
        if len(raw) > 260 or raw.lower().startswith(("http://", "https://")):
            continue
        p = Path(raw)
        if not _ARTIFACT_RE.fullmatch(p.name):
            # Un nom de sortie peut lui aussi contenir des espaces.
            if not _ARTIFACT_RE.fullmatch(p.name.replace(" ", "_")):
                continue
        if not p.is_absolute():
            p = ROOT / raw
        try:
            if p.is_file():
                path = str(p.resolve())
                if path not in out:
                    out.append(path)
        except (OSError, ValueError):
            continue
        if len(out) >= 12:
            break
    return out


class WorkflowEngine:
    def __init__(self, executor: Callable[[str, Dict[str, Any]], Awaitable[Any]],
                 db_path: Optional[Path] = None, max_parallel: int = 3,
                 default_timeout: float = 600.0) -> None:
        self.executor = executor
        self.db_path = Path(db_path or DB_PATH)
        self.max_parallel = max(1, int(max_parallel))
        self.default_timeout = float(default_timeout)
        self._lock = threading.RLock()
        self._tasks: Dict[str, asyncio.Task] = {}
        self._live: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._init()

    # ------------------------------------------------------------------ DB
    def _conn(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init(self) -> None:
        with self._lock, closing(self._conn()) as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS workflows(
              id TEXT PRIMARY KEY, title TEXT, request TEXT, status TEXT,
              plan TEXT, result TEXT, error TEXT, metadata TEXT,
              idempotency_key TEXT,
              cancel_requested INTEGER DEFAULT 0,
              created REAL, updated REAL
            );
            CREATE TABLE IF NOT EXISTS workflow_steps(
              id TEXT, workflow_id TEXT, idx INTEGER, tool TEXT, args TEXT,
              status TEXT, attempts INTEGER DEFAULT 0, output TEXT, error TEXT,
              started REAL, finished REAL, depends TEXT,
              PRIMARY KEY(workflow_id, id)
            );
            CREATE TABLE IF NOT EXISTS workflow_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT,
              ts REAL, kind TEXT, detail TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_wf_updated ON workflows(updated DESC);
            CREATE INDEX IF NOT EXISTS ix_wf_events ON workflow_events(workflow_id, id);
            """)
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(workflows)").fetchall()}
            if "idempotency_key" not in columns:
                conn.execute("ALTER TABLE workflows ADD COLUMN idempotency_key TEXT")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_wf_idempotency ON workflows(idempotency_key) "
                         "WHERE idempotency_key IS NOT NULL AND idempotency_key <> ''")
            conn.commit()

    def _event(self, wf_id: str, kind: str, detail: Any = "",
               conn: Optional[sqlite3.Connection] = None) -> None:
        row = (wf_id, _now(), kind,
               json.dumps(detail, ensure_ascii=False, default=str)[:2000])
        if conn is not None:
            conn.execute("INSERT INTO workflow_events(workflow_id, ts, kind, detail) "
                         "VALUES(?,?,?,?)", row)
            return
        with self._lock, closing(self._conn()) as own:
            own.execute("INSERT INTO workflow_events(workflow_id, ts, kind, detail) "
                        "VALUES(?,?,?,?)", row)
            own.commit()

    # -------------------------------------------------------------- création
    def create(self, plan: Dict[str, Any], title: str = "",
               request: str = "", metadata: Optional[Dict[str, Any]] = None,
               *, draft: bool = False, idempotency_key: str = "") -> str:
        plan = _normalize_plan(plan)
        steps = plan["steps"]
        if (((plan.get("understanding") or {}).get("policy") or {}).get("no_execution")):
            draft = True
        if plan.get("understanding"):
            from gateway.agent.request_contract import validate_plan
            errors = validate_plan(plan)
            if errors:
                raise ValueError("Plan incompatible avec la demande : " + " ".join(errors))
        if not steps:
            raise ValueError("plan sans étapes")
        wf_id = "wf_" + uuid.uuid4().hex[:12]
        now = _now()
        idem = str(idempotency_key or "").strip()[:200]
        with self._lock, closing(self._conn()) as conn:
            # Serialize the lookup + insert across engine instances as well.
            conn.execute("BEGIN IMMEDIATE")
            if idem:
                existing = conn.execute(
                    "SELECT id FROM workflows WHERE idempotency_key=?", (idem,)
                ).fetchone()
                if existing:
                    return str(existing["id"])
            conn.execute(
                "INSERT INTO workflows(id,title,request,status,plan,result,error,metadata,"
                "idempotency_key,cancel_requested,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (wf_id, title or (request[:80] if request else "workflow"), request,
                 "draft" if draft else "pending", json.dumps(plan, ensure_ascii=False, default=str),
                 "", "", json.dumps(metadata or {}, ensure_ascii=False), idem, 0, now, now))
            for i, step in enumerate(steps, 1):
                sid = str(step.get("id") or f"s{i}")
                conn.execute(
                    "INSERT INTO workflow_steps(id,workflow_id,idx,tool,args,status,attempts,"
                    "output,error,started,finished,depends) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, wf_id, i, str(step.get("tool") or ""),
                     json.dumps(step.get("args") or {}, ensure_ascii=False, default=str),
                     "pending", 0, "", "", 0, 0,
                     json.dumps(step.get("depends_on") or [])))
            self._event(wf_id, "prepared" if draft else "created",
                        {"steps": len(steps), "title": title}, conn=conn)
            conn.commit()
        return wf_id

    # -------------------------------------------------------------- lecture
    def get(self, wf_id: str, *, include_artifacts: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone()
            if row is None:
                return None
            steps = [dict(r) for r in conn.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY idx", (wf_id,))]
        data = dict(row)
        data["plan"] = json.loads(data.get("plan") or "{}")
        data["metadata"] = json.loads(data.get("metadata") or "{}")
        try:
            data["result"] = json.loads(data.get("result") or "{}")
        except Exception:
            data["result"] = {}
        out_steps = []
        artifacts: List[str] = []
        for s in steps:
            s["args"] = json.loads(s.get("args") or "{}")
            s["depends_on"] = json.loads(s.get("depends") or "[]")
            if include_artifacts:
                artifacts.extend(extract_artifacts(s.get("output") or ""))
            out_steps.append(s)
        data["steps"] = out_steps
        data["artifacts"] = list(dict.fromkeys(artifacts))
        data["cancel_requested"] = bool(data.get("cancel_requested"))
        return data

    def update_metadata(self, wf_id: str, updates: Dict[str, Any]) -> bool:
        """Met à jour des marqueurs de suivi sans réécrire le plan."""
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT metadata FROM workflows WHERE id=?", (wf_id,)).fetchone()
            if row is None:
                return False
            try:
                metadata = json.loads(row[0] or "{}")
            except Exception:
                metadata = {}
            metadata.update(updates or {})
            conn.execute("UPDATE workflows SET metadata=?, updated=? WHERE id=?",
                         (json.dumps(metadata, ensure_ascii=False, default=str), _now(), wf_id))
            conn.commit()
        return True

    def live_steps(self, wf_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(step) for step in self._live.get(wf_id, {}).values()]

    def list(self, limit: int = 30) -> List[Dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        with self._lock, closing(self._conn()) as conn:
            rows = conn.execute("SELECT id,title,request,status,created,updated,error "
                                "FROM workflows ORDER BY updated DESC LIMIT ?",
                                (limit,)).fetchall()
        return [dict(r) for r in rows]

    def events(self, wf_id: str, after: int = 0, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock, closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT id,ts,kind,detail FROM workflow_events WHERE workflow_id=? AND id>? "
                "ORDER BY id LIMIT ?", (wf_id, int(after), max(1, min(500, int(limit))))).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["detail"] = json.loads(item["detail"])
            except Exception:
                pass
            out.append(item)
        return out

    def watch_state(self, wf_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT status,updated,(SELECT COALESCE(MAX(id),0) FROM workflow_events "
                "WHERE workflow_id=w.id) AS last_event FROM workflows AS w WHERE id=?", (wf_id,)
            ).fetchone()
            if row is None:
                return None
            return {**dict(row), "live": self.live_steps(wf_id)}

    async def _invoke(self, wf_id: str, sid: str, tool: str, args: Dict[str, Any],
                      timeout: float, *, attempt: int = 1, fallback: bool = False) -> Any:
        info = {"step": sid, "tool": tool, "started": _now(), "attempt": attempt,
                "fallback": fallback}
        self._event(wf_id, "step_fallback_started" if fallback else "step_started",
                    {"step": sid, "tool": tool, "attempt": attempt})
        with self._lock:
            active = self._live.setdefault(wf_id, {})
            active[sid] = info

        def update(details: Dict[str, Any]) -> None:
            with self._lock:
                if active.get(sid) is not info:
                    return
                previous = _active_phase(info)
                info.update(details)
                phase = _active_phase(info)
            if phase and phase != previous:
                self._event(wf_id, "step_phase", {"step": sid, "tool": tool, "phase": phase})

        token = _progress_sink.set(update)
        try:
            return await asyncio.wait_for(self.executor(tool, args), timeout=timeout)
        finally:
            _progress_sink.reset(token)
            with self._lock:
                active.pop(sid, None)
                if not active:
                    self._live.pop(wf_id, None)

    def active_work(self) -> Dict[str, Any]:
        with self._lock, closing(self._conn()) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM workflows WHERE status IN ('pending','running')"
            ).fetchone()[0]
            steps = conn.execute(
                "SELECT s.workflow_id,s.id FROM workflow_steps AS s "
                "JOIN workflows AS w ON w.id=s.workflow_id "
                "WHERE w.status='running' AND s.status='running' "
                "ORDER BY s.started DESC LIMIT 40"
            ).fetchall()
            active = []
            for row in steps:
                action = self._live.get(row["workflow_id"], {}).get(row["id"])
                if action is None:
                    continue
                active.append({"workflow_id": row["workflow_id"], "tool": action["tool"],
                               "started": action["started"], "phase": _active_phase(action),
                               "progress": action.get("progress")})
        return {"workflows": count, "steps": active}

    def recover(self) -> int:
        """Au démarrage : marque les exécutions orphelines comme interrompues."""
        with self._lock, closing(self._conn()) as conn:
            n = conn.execute("UPDATE workflows SET status='interrupted', updated=? "
                             "WHERE status IN ('running','pending')", (_now(),)).rowcount
            conn.execute("UPDATE workflow_steps SET status='interrupted' "
                         "WHERE status='running'")
            conn.commit()
        return int(n or 0)

    # --------------------------------------------------------------- lancement
    def start(self, plan: Dict[str, Any], title: str = "", request: str = "",
              metadata: Optional[Dict[str, Any]] = None,
              idempotency_key: str = "") -> str:
        wf_id = self.create(plan, title, request, metadata,
                            idempotency_key=idempotency_key)
        self._launch(wf_id)
        return wf_id

    def launch_draft(self, wf_id: str) -> Dict[str, Any]:
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT status,metadata,plan FROM workflows WHERE id=?",
                               (wf_id,)).fetchone()
            if row is None:
                return {"ok": False, "error": "workflow introuvable"}
            metadata = json.loads(row["metadata"] or "{}")
            plan = json.loads(row["plan"] or "{}")
            if plan.get("understanding"):
                from gateway.agent.request_contract import validate_plan
                errors = validate_plan(plan)
                if errors:
                    return {"ok": False, "error": " ".join(errors)}
            if row["status"] != "draft":
                if metadata.get("draft_confirmed"):
                    return {"ok": True, "id": wf_id, "status": row["status"]}
                return {"ok": False, "error": "ce plan ne peut pas être lancé"}
            metadata["draft_confirmed"] = True
            conn.execute("UPDATE workflows SET status='pending',updated=?,metadata=? WHERE id=?",
                         (_now(), json.dumps(metadata, ensure_ascii=False), wf_id))
            self._event(wf_id, "launched", {}, conn=conn)
            conn.commit()
        self._launch(wf_id)
        return {"ok": True, "id": wf_id, "status": "pending"}

    def _launch(self, wf_id: str) -> None:
        existing = self._tasks.get(wf_id)
        if existing and not existing.done():
            return
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT status FROM workflows WHERE id=?", (wf_id,)).fetchone()
        # Repeated requests must neither confirm drafts nor resume terminal or
        # interrupted workflows. Those transitions have explicit entry points.
        if row is None or row["status"] != "pending":
            return
        task = asyncio.create_task(self._run(wf_id))
        self._tasks[wf_id] = task

        def _done(_t: asyncio.Task, _id: str = wf_id) -> None:
            if self._tasks.get(_id) is _t:
                self._tasks.pop(_id, None)
        task.add_done_callback(_done)

    async def wait(self, wf_id: str, timeout: float = 30.0) -> Dict[str, Any]:
        task = self._tasks.get(wf_id)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=max(0.1, timeout))
            except asyncio.TimeoutError:
                pass
        return self.get(wf_id) or {"id": wf_id, "status": "unknown"}

    # ---------------------------------------------------------------- exécution
    async def _run(self, wf_id: str) -> None:
        try:
            await self._execute(wf_id)
        except asyncio.CancelledError:
            self._cancel_pending(wf_id)
            self._set_workflow(wf_id, "cancelled", error="arrêt demandé")
            raise
        except Exception as exc:  # noqa: BLE001
            self._set_workflow(wf_id, "failed", error=f"{type(exc).__name__}: {exc}")

    async def _execute(self, wf_id: str) -> None:
        self._set_workflow(wf_id, "running")
        while True:
            if self._cancel_requested(wf_id):
                self._cancel_pending(wf_id)
                self._set_workflow(wf_id, "cancelled", error="arrêt demandé")
                return
            steps = self.get(wf_id, include_artifacts=False)
            if steps is None:
                return
            states = {s["id"]: s for s in steps["steps"]}
            pending = [s for s in steps["steps"] if s["status"] in ("pending", "interrupted")]
            if not pending:
                statuses = [s["status"] for s in steps["steps"]]
                if any(s == "failed" for s in statuses):
                    final = "completed_with_errors"
                elif any(s == "blocked" for s in statuses):
                    final = "completed_with_errors"
                else:
                    final = "completed"
                self._finalize(wf_id, final)
                return
            ready = []
            for step in pending:
                deps = step.get("depends_on") or []
                if all(states.get(d, {}).get("status") == "completed" for d in deps):
                    ready.append(step)
            if not ready:
                for step in pending:
                    deps = step.get("depends_on") or []
                    broken = [d for d in deps if states.get(d, {}).get("status") in
                              ("failed", "blocked", "cancelled", "interrupted")]
                    self._update_step(wf_id, step["id"], "blocked",
                                      error="dépendance non satisfaite: " + ", ".join(broken))
                self._finalize(wf_id, "completed_with_errors")
                return
            # Parallélisme explicite : les étapes d'un même groupe > 0 partent ensemble.
            plan_steps = {str(s.get("id")): s for s in
                          (steps.get("plan") or {}).get("steps", [])}
            group = int((plan_steps.get(str(ready[0]["id"])) or {}).get("parallel_group") or 0)
            batch = [ready[0]]
            if group:
                for step in ready[1:]:
                    pg = int((plan_steps.get(str(step["id"])) or {}).get("parallel_group") or 0)
                    if pg == group:
                        batch.append(step)
            batch = batch[:self.max_parallel]
            if len(batch) > 1:
                await asyncio.gather(*(self._execute_step(wf_id, s) for s in batch))
            else:
                await self._execute_step(wf_id, batch[0])

    async def _execute_step(self, wf_id: str, step: Dict[str, Any]) -> None:
        wf = self.get(wf_id, include_artifacts=False) or {}
        plan_step = next((s for s in (wf.get("plan") or {}).get("steps", [])
                          if str(s.get("id")) == str(step.get("id"))), {})
        if plan_step.get("condition") and not self._condition(plan_step["condition"], wf):
            self._update_step(wf_id, step["id"], "skipped", output="condition fausse")
            self._event(wf_id, "step_skipped", {"step": step["id"], "tool": step.get("tool")})
            return
        args = self._resolve(plan_step.get("args") or step.get("args") or {}, wf)
        # Reconstitue le contexte depuis les étapes persistées de ce workflow.
        try:
            from gateway.agent import context_intel as _ci
            context = _ci.ContextIntel(path=None)
            producers = (
                done for done in wf.get("steps", []) if done["status"] == "completed"
            )
            for done in sorted(producers, key=lambda item: item["finished"]):
                context.record(done["tool"], done["args"], done["output"])
            args = context.enrich_args(step.get("tool") or "", args)
        except Exception:
            pass
        retries = max(0, int(plan_step.get("retries") or 0))
        timeout = float(plan_step.get("timeout") or self.default_timeout)
        fallbacks = list(plan_step.get("fallback") or [])
        errors: List[str] = []
        attempts = 0
        for attempt in range(retries + 1):
            if self._cancel_requested(wf_id):
                self._update_step(wf_id, step["id"], "cancelled", error="arrêt demandé")
                return
            attempts += 1
            self._update_step(wf_id, step["id"], "running", attempts=attempts,
                              started=_now(), error="")
            try:
                result = await self._invoke(wf_id, step["id"], step.get("tool") or "",
                                            args, timeout, attempt=attempts)
                output = result if isinstance(result, str) else json.dumps(
                    result, ensure_ascii=False, default=str)
                if result is None or not output.strip():
                    raise RuntimeError("sortie outil vide")
                if is_failure(output):
                    raise RuntimeError(output[:1200])
                if len(output) > 1_000_000:
                    raise RuntimeError("Sortie outil trop volumineuse : fournir un artefact, aucune troncature implicite autorisée")
                self._update_step(wf_id, step["id"], "completed",
                                  output=output, finished=_now())
                self._event(wf_id, "step_completed", {"step": step["id"],
                                                      "tool": step.get("tool")})
                return
            except asyncio.TimeoutError:
                errors.append(f"délai {timeout:g}s dépassé")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}"[:600])
            self._update_step(wf_id, step["id"], "running", error=" ; ".join(errors)[-1200:])
            if attempt < retries:
                self._event(wf_id, "step_retry", {"step": step["id"], "tool": step.get("tool"),
                                                 "attempt": attempts + 1, "error": errors[-1]})
                await asyncio.sleep(min(5.0, 0.5 * (2 ** attempt)))
        # Repli : outils alternatifs déclarés par le planificateur.
        for fb in fallbacks:
            fb_tool = str(fb.get("tool") or "")
            if not fb_tool or self._cancel_requested(wf_id):
                continue
            fb_args = self._resolve(fb.get("args") or args, wf)
            try:
                result = await self._invoke(wf_id, step["id"], fb_tool, fb_args, timeout,
                                            fallback=True)
                output = result if isinstance(result, str) else json.dumps(
                    result, ensure_ascii=False, default=str)
                if result is not None and not is_failure(output) and len(output) <= 1_000_000:
                    self._update_step(wf_id, step["id"], "completed",
                                      output=f"[repli {fb_tool}]\n{output}",
                                      finished=_now(), error="")
                    self._event(wf_id, "step_fallback", {"step": step["id"], "tool": fb_tool})
                    return
                errors.append(f"{fb_tool}: {str(output)[:300]}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{fb_tool}: {type(exc).__name__}: {exc}"[:300])
        self._update_step(wf_id, step["id"], "failed", error=" ; ".join(errors)[-1500:],
                          finished=_now())
        self._event(wf_id, "step_failed", {"step": step["id"], "errors": errors[-3:]})
        # Casebook : le symptôme RÉEL est conservé (résolu=false). C'est une
        # trace, pas une réparation inventée.
        try:
            from gateway.agent import obstacles as _obstacles
            _obstacles.record(str(step.get("tool") or ""),
                              " ; ".join(errors)[-800:], resolved=False,
                              evidence={"workflow": wf_id, "step": step["id"]})
        except Exception:  # noqa: BLE001 - jamais bloquant
            pass

    # --------------------------------------------------------------- reprise
    def resume(self, wf_id: str) -> Dict[str, Any]:
        data = self.get(wf_id)
        if data is None:
            return {"ok": False, "error": "workflow introuvable"}
        if data["status"] not in ("failed", "cancelled", "interrupted",
                                  "blocked", "completed_with_errors"):
            return {"ok": False, "error": "ce workflow ne peut pas être repris"}
        metadata = data.get("metadata") or {}
        if metadata.get("prepared") and not metadata.get("draft_confirmed"):
            return {"ok": False, "error": "ce plan n'a jamais été lancé"}
        with self._lock, closing(self._conn()) as conn:
            conn.execute("UPDATE workflow_steps SET status='pending', error='', output='', "
                         "attempts=0, started=0, finished=0 "
                         "WHERE workflow_id=? AND status IN "
                         "('failed','cancelled','interrupted','blocked')", (wf_id,))
            conn.execute("UPDATE workflows SET status='pending', cancel_requested=0, "
                         "error='', result='', updated=? WHERE id=?", (_now(), wf_id))
            self._event(wf_id, "resumed", {}, conn=conn)
            conn.commit()
        self._launch(wf_id)
        return {"ok": True, "id": wf_id, "status": "pending"}

    async def cancel(self, wf_id: str) -> Dict[str, Any]:
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT status FROM workflows WHERE id=?", (wf_id,)).fetchone()
            if row is None:
                return {"ok": False, "error": "workflow introuvable"}
            if row["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                return {"ok": True, "id": wf_id, "status": row["status"]}
            conn.execute("UPDATE workflows SET cancel_requested=1, updated=? WHERE id=?",
                         (_now(), wf_id))
            self._event(wf_id, "cancel_requested", {}, conn=conn)
            conn.commit()
        task = self._tasks.get(wf_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._cancel_pending(wf_id)
        status = (self.get(wf_id) or {}).get("status")
        if status not in ("completed", "completed_with_errors", "failed", "cancelled"):
            self._set_workflow(wf_id, "cancelled", error="arrêt demandé")
            status = "cancelled"
        return {"ok": True, "id": wf_id, "status": status}

    # -------------------------------------------------------------- auxiliaires
    def _cancel_requested(self, wf_id: str) -> bool:
        with self._lock, closing(self._conn()) as conn:
            row = conn.execute("SELECT cancel_requested FROM workflows WHERE id=?",
                               (wf_id,)).fetchone()
        return bool(row and row[0])

    def _cancel_pending(self, wf_id: str) -> None:
        with self._lock, closing(self._conn()) as conn:
            conn.execute("UPDATE workflow_steps SET status='cancelled', finished=? "
                         "WHERE workflow_id=? AND status IN ('pending','running','interrupted')",
                         (_now(), wf_id))
            conn.commit()

    def _set_workflow(self, wf_id: str, status: str, error: str = "") -> None:
        with self._lock, closing(self._conn()) as conn:
            conn.execute("UPDATE workflows SET status=?, error=?, updated=? WHERE id=?",
                         (status, error[:2000], _now(), wf_id))
            self._event(wf_id, "status", {"status": status, "error": error[:300]}, conn=conn)
            conn.commit()

    def _finalize(self, wf_id: str, status: str) -> None:
        data = self.get(wf_id) or {}
        steps = [{"id": s["id"], "tool": s["tool"], "status": s["status"],
                  "output": s.get("output") or "", "error": s.get("error") or ""}
                 for s in data.get("steps", [])]
        result = {"steps": steps, "artifacts": data.get("artifacts") or []}
        # Auto-évaluation mesurée de fin de tâche (aucun LLM) : fichiers
        # réellement présents, versions de livrable, verdict explicite.
        try:
            from gateway.agent import evaluation as _evaluation
            result["evaluation"] = _evaluation.evaluate(steps, result["artifacts"])
        except Exception as exc:  # noqa: BLE001 - jamais bloquant
            result["evaluation"] = {"ok": False, "verdict": "inconnu",
                                    "error": type(exc).__name__ + ": " + str(exc)[:160]}
        with self._lock, closing(self._conn()) as conn:
            conn.execute("UPDATE workflows SET status=?, result=?, updated=? WHERE id=?",
                         (status, json.dumps(result, ensure_ascii=False, default=str),
                          _now(), wf_id))
            self._event(wf_id, "finished", {"status": status,
                                          "artifacts": result["artifacts"]}, conn=conn)
            conn.commit()

    def _update_step(self, wf_id: str, sid: str, status: str, **fields: Any) -> None:
        allowed = ("output", "error", "attempts", "started", "finished")
        sets = ["status=?"]
        vals: List[Any] = [status]
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        vals.extend([wf_id, sid])
        with self._lock, closing(self._conn()) as conn:
            conn.execute(f"UPDATE workflow_steps SET {', '.join(sets)} "
                         f"WHERE workflow_id=? AND id=?", vals)
            conn.execute("UPDATE workflows SET updated=? WHERE id=?", (_now(), wf_id))
            conn.commit()

    def _condition(self, expr: str, wf: Dict[str, Any]) -> bool:
        text = str(expr or "").strip()
        if not text or text in ("always", "true"):
            return True
        m = re.match(r"^([A-Za-z0-9_]+)\.(output|status|ok)\s*(==|!=|contains|not_contains|exists)?\s*(.*)$",
                     text)
        if not m:
            return True
        sid, field, op, value = m.groups()
        step = next((s for s in wf.get("steps", []) if s["id"] == sid), None)
        if step is None:
            return False
        actual = step.get("output") if field == "output" else (
            step.get("status") if field == "status" else step.get("status") == "completed")
        if op == "exists":
            return bool(actual)
        value = value.strip().strip("'\"")
        if op == "contains":
            return value in str(actual)
        if op == "not_contains":
            return value not in str(actual)
        if op == "!=":
            return str(actual) != value
        if op == "==":
            return str(actual) == value
        return True

    def _resolve(self, value: Any, wf: Dict[str, Any]) -> Any:
        steps = {s["id"]: s for s in wf.get("steps", [])}

        def field(sid: str, name: str) -> str:
            step = steps.get(sid) or {}
            if name == "project":
                text = str(step.get("output") or "")
                m = re.search(r'"(?:project|project_id|id)"\s*:\s*"([^"]+)"', text)
                return m.group(1) if m else ""
            if name == "result":
                return str(step.get("output") or "")
            return str(step.get("output") or "")

        if isinstance(value, str):
            def repl(m: re.Match) -> str:
                sid = m.group(1) or m.group(3)
                name = m.group(2) or m.group(4)
                return field(sid, name)
            text = _STEP_REF.sub(repl, value)
            text = _INPUT_REF.sub(
                lambda m: str((wf.get("metadata") or {}).get("inputs", {}).get(m.group(1), "")
                              or (wf.get("metadata") or {}).get(m.group(1), "")), text)
            return text
        if isinstance(value, list):
            return [self._resolve(v, wf) for v in value]
        if isinstance(value, dict):
            return {k: self._resolve(v, wf) for k, v in value.items()}
        return value
