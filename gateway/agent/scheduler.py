"""Planificateur persistant et cycle quotidien autonome (étape 4).

Caractéristiques appliquées par le code :
  * état en SQLite (`scheduler_state`, `cycle_runs`, `daily_usage`) ;
  * rattrapage au démarrage : si l'heure prévue est passée, un seul cycle est
    lancé, `last_day` empêchant le doublon ;
  * reprise exacte : un cycle `running` interrompu est repris ; les tâches
    `done` ne sont pas rejouées, la tâche `doing` repart de son checkpoint ;
  * plafonds quotidiens (pas, tokens, secondes, appels externes) vérifiés
    AVANT chaque étape ; pause/stop lus entre deux tâches ;
  * détection de dérive : même action répétée sans progrès, tâche figée,
    objectif modifié → arrêt propre + note dans le rapport + statut bloqué ;
  * watchdog : vérifie les services, redémarre via `restart_cmd` configurée
    avec un nombre maximal de redémarrages, journalise dans `audit`.
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from gateway.agent import store
from gateway.agent.memory import MemoryService
from gateway.agent.missions import MissionService, _day

DEFAULT_DRIFT_REPEAT = 3
DEFAULT_STUCK_HOURS = 3


class CyclePaused(Exception):
    pass


class CycleStopped(Exception):
    pass


class CycleCrash(BaseException):
    """Utilisé par les tests pour simuler un plantage au milieu d'un cycle."""


def compute_next_run(schedule: dict, now: float) -> float:
    interval = schedule.get("interval_seconds")
    if interval:
        return now + max(30.0, float(interval))
    time_of_day = str(schedule.get("time_of_day") or "09:00")
    try:
        hour, minute = [int(x) for x in time_of_day.split(":")[:2]]
    except Exception:
        hour, minute = 9, 0
    weekdays = {int(x) for x in (schedule.get("weekdays") or [1, 2, 3, 4, 5])}
    base = datetime.fromtimestamp(now)
    for offset in range(0, 9):
        cand = (base + timedelta(days=offset)).replace(hour=hour, minute=minute,
                                                       second=0, microsecond=0)
        if cand.timestamp() > now and cand.isoweekday() in weekdays:
            return cand.timestamp()
    return now + 86400.0


class Scheduler:
    def __init__(
        self,
        missions: MissionService,
        memory: MemoryService,
        tool_executor: Callable[[str, dict], Awaitable[str]],
        now_fn: Callable[[], float] = time.time,
        llm_fn: Optional[Callable[[dict], Awaitable[tuple]]] = None,
        tools_fn: Optional[Callable[[], list]] = None,
        tick_seconds: float = 60.0,
        drift_repeat: int = DEFAULT_DRIFT_REPEAT,
        stuck_task_hours: float = DEFAULT_STUCK_HOURS,
        watchdog_services: Optional[list[dict]] = None,
        watchdog_interval: float = 120.0,
        watchdog_max_restarts: int = 2,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        synth_fn: Optional[Callable[[str, Any, str], Optional[dict]]] = None,
    ) -> None:
        self.missions = missions
        self.memory = memory
        self.tool = tool_executor
        self.now = now_fn
        self.llm = llm_fn
        self.tools = tools_fn or (lambda: [])
        # Repli : nom d'outil écrit en texte par le petit modèle (même filet
        # que l'orchestrateur) — sinon une tâche-prompt n'exécute rien.
        self.synth = synth_fn
        self.tick_seconds = max(5.0, float(tick_seconds))
        self.drift_repeat = max(2, int(drift_repeat))
        self.stuck_task_hours = max(0.0, float(stuck_task_hours))
        self.watchdog_services = watchdog_services or []
        self.watchdog_interval = max(0.0, float(watchdog_interval))
        self.watchdog_max_restarts = max(0, int(watchdog_max_restarts))
        self.sleep = sleep_fn
        self._lock = asyncio.Lock()
        self._loop_task: Optional[asyncio.Task] = None
        self._maintenance_task: Optional[asyncio.Task] = None
        self._watchdog_lock = asyncio.Lock()
        self._keylife_lock = asyncio.Lock()
        self._stop = False
        self._last_watchdog = 0.0
        self._restarts: dict[str, int] = {}

    # ------------------------------------------------------------------ état

    def _conn(self):
        return store.connect(self.missions.db_path)

    def scheduler_state(self, mission_id: str) -> dict:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM scheduler_state WHERE mission_id=?",
                               (mission_id,)).fetchone()
            return dict(row) if row else {"mission_id": mission_id, "next_run": 0.0,
                                          "last_run": 0.0, "last_day": "", "failures": 0}
        finally:
            conn.close()

    def _set_scheduler_state(self, mission_id: str, **fields: Any) -> None:
        current = self.scheduler_state(mission_id)
        current.update(fields)
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO scheduler_state(mission_id, next_run, last_run, last_day, "
                "failures, updated) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(mission_id) DO UPDATE SET next_run=excluded.next_run, "
                "last_run=excluded.last_run, last_day=excluded.last_day, "
                "failures=excluded.failures, updated=excluded.updated",
                (mission_id, float(current.get("next_run") or 0),
                 float(current.get("last_run") or 0), str(current.get("last_day") or ""),
                 int(current.get("failures") or 0), self.now()))
            conn.commit()
        finally:
            conn.close()

    def recover_interrupted_cycles(self) -> list[dict]:
        """Audit de démarrage : aucun cycle ne reste « running » pour toujours.

        * même jour + mission active -> le planificateur est remis à « dû »
          et le prochain tick reprend le cycle existant (tâches `doing` reset) ;
        * jour passé, mission absente/pause/bloquée ou doublon -> le cycle est
          clos « interrupted » / « superseded », jamais faussement « done ».
        """
        today = _day(self.now())
        conn = self._conn()
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM cycle_runs WHERE status='running' ORDER BY started DESC"
            ).fetchall()]
        finally:
            conn.close()
        seen: set[tuple[str, str]] = set()
        out: list[dict] = []
        for row in rows:
            mid = str(row.get('mission_id') or '')
            day = str(row.get('day') or '')
            cid = str(row.get('id') or '')
            key = (mid, day)
            mission = self.missions.get_mission(mid)
            duplicate = key in seen
            seen.add(key)
            active = bool(mission and mission.get('status') == 'active')
            if not duplicate and active and day == today:
                self._set_scheduler_state(mid, next_run=0.0, last_day='')
                out.append({'mission_id': mid, 'day': day, 'cycle_id': cid,
                            'action': 'resume'})
                continue
            status = 'superseded' if duplicate else 'interrupted'
            note = (f'Cycle {day} {status} au redémarrage '
                    f"(mission {'absente' if not mission else mission.get('status')})")
            self._finish_cycle(cid, status, note)
            if mission:
                self.missions.append_journal(mid, note)
            out.append({'mission_id': mid, 'day': day, 'cycle_id': cid,
                        'action': status})
        return out

    def is_due(self, mission: dict) -> bool:
        if mission.get("status") != "active":
            return False
        # Les missions pilotées par AutonomousMissionController ont leur propre
        # boucle et leur propre budget : le scheduler ne doit pas les relancer.
        if (mission.get("schedule") or {}).get("autonomy"):
            return False
        state = self.scheduler_state(mission["id"])
        now = self.now()
        schedule = mission.get("schedule") or {}
        if state.get("last_day") == _day(now) and not schedule.get("interval_seconds"):
            return False
        if not state.get("next_run"):
            return True
        return now >= float(state["next_run"])

    # ------------------------------------------------------------------ boucle

    async def run_forever(self) -> None:
        while not self._stop:
            try:
                await self.tick()
            except Exception:
                pass
            await self.sleep(self.tick_seconds)

    async def _run_forever(self) -> None:
        """Reprise AVANT la première boucle : un cycle interrompu ne doit pas
        attendre que son prochain créneau redevienne dû."""
        try:
            recovered = self.recover_interrupted_cycles()
            if recovered:
                print(f"[scheduler] reprise : {len(recovered)} cycle(s) interrompu(s)", flush=True)
        except Exception as exc:  # noqa: BLE001 — ne bloque jamais le démarrage
            print(f"[scheduler] reprise impossible : {type(exc).__name__}: {exc}", flush=True)
        await self.run_forever()

    async def _maintenance_loop(self) -> None:
        """Watchdog et audit de clés INDÉPENDANTS du cycle de mission.

        Un cycle peut durer des heures ; la surveillance des services ne doit
        pas attendre sa fin pour réagir. Les deux tâches partagent des verrous
        pour éviter un double redémarrage.
        """
        while not self._stop:
            try:
                await self.watchdog_tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            try:
                await self.keylife_tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            await self.sleep(max(5.0, min(60.0, self.tick_seconds)))

    def start_background(self) -> None:
        self._stop = False
        if not self._loop_task or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._run_forever())
        if not self._maintenance_task or self._maintenance_task.done():
            self._maintenance_task = asyncio.create_task(self._maintenance_loop())

    async def stop_background(self) -> None:
        self._stop = True
        tasks = [t for t in (self._loop_task, self._maintenance_task) if t and not t.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def tick(self) -> dict:
        async with self._lock:
            ran: list[str] = []
            for mission in self.missions.list_missions("active"):
                if self.is_due(mission):
                    try:
                        result = await self.run_cycle(mission["id"])
                        ran.append(f"{mission['id']}:{result.get('status')}")
                    except CycleCrash:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.missions.append_journal(
                            mission["id"], f"Cycle en erreur : {type(exc).__name__}: {exc}")
                        ran.append(f"{mission['id']}:error")
            await self.watchdog_tick()
            await self.keylife_tick()
            return {"ran": ran}

    async def keylife_tick(self) -> None:
        """Audit quotidien des clés (1×/20 h, sondes GET gratuites) hors boucle
        d'événement — n'échoue jamais le tick, ne bloque rien."""
        async with self._keylife_lock:
            await self._keylife_tick_locked()

    async def _keylife_tick_locked(self) -> None:
        try:
            from gateway.agent import keylife
            import asyncio
            res = await asyncio.to_thread(keylife.run, False)
            if not res.get("skipped"):
                print(f"[keylife] {res}", flush=True)
        except Exception:  # noqa: BLE001 — l'audit est opportuniste
            pass

    # ------------------------------------------------------------------ watchdog

    def _audit(self, connector: str, action: str, risk: str, mode: str,
               status: str, detail: str, mission_id: str = "") -> None:
        conn = self._conn()
        try:
            conn.execute("INSERT INTO audit(ts, mission_id, connector, action, risk, mode, "
                         "status, detail) VALUES (?,?,?,?,?,?,?,?)",
                         (self.now(), mission_id, connector, action, risk, mode, status,
                          detail[:1000]))
            conn.commit()
        finally:
            conn.close()

    async def watchdog_tick(self) -> list[dict]:
        async with self._watchdog_lock:
            return await self._watchdog_tick_locked()

    async def _watchdog_tick_locked(self) -> list[dict]:
        if self.watchdog_interval > 0 and self.now() - self._last_watchdog < self.watchdog_interval:
            return []
        self._last_watchdog = self.now()
        results: list[dict] = []
        for svc in self.watchdog_services:
            name = str(svc.get("name") or svc.get("url") or "service")
            url = str(svc.get("url") or "")
            if not url:
                continue
            ok, detail = await asyncio.to_thread(self._probe, url)
            result = {"name": name, "ok": ok, "detail": detail}
            if not ok:
                restart_cmd = str(svc.get("restart_cmd") or "")
                count = self._restarts.get(name, 0)
                if restart_cmd and count < self.watchdog_max_restarts:
                    started = await asyncio.to_thread(self._run_restart, restart_cmd)
                    self._restarts[name] = count + 1
                    result["restarted"] = started
                    result["restart_count"] = self._restarts[name]
                    self._audit("watchdog", f"restart:{name}", "irreversible", "auto",
                                "ok" if started else "error", detail)
                else:
                    result["restarted"] = False
                    result["restart_count"] = count
                    self._audit("watchdog", f"down:{name}", "read", "auto", "error", detail)
            results.append(result)
        return results

    def _probe(self, url: str) -> tuple[bool, str]:
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=4) as resp:
                return 200 <= resp.status < 500, f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return exc.code < 500, f"HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"[:200]

    def _run_restart(self, cmd: str) -> bool:
        import subprocess
        try:
            proc = subprocess.run(cmd, shell=True, capture_output=True, timeout=30)
            return proc.returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------------ cycle

    def _running_cycle(self, mission_id: str, day: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM cycle_runs WHERE mission_id=? AND day=? AND status='running' "
                "ORDER BY started DESC LIMIT 1", (mission_id, day)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def _new_cycle(self, mission_id: str, day: str) -> dict:
        import uuid
        cid = f"c-{uuid.uuid4().hex[:10]}"
        conn = self._conn()
        try:
            conn.execute("INSERT INTO cycle_runs(id, mission_id, day, started, status) "
                         "VALUES (?,?,?,?,?)",
                         (cid, mission_id, day, self.now(), "running"))
            conn.commit()
        finally:
            conn.close()
        return {"id": cid, "mission_id": mission_id, "day": day, "status": "running"}

    def _finish_cycle(self, cycle_id: str, status: str, report: str) -> None:
        conn = self._conn()
        try:
            conn.execute("UPDATE cycle_runs SET status=?, report=?, finished=? WHERE id=?",
                         (status, report, self.now(), cycle_id))
            conn.commit()
        finally:
            conn.close()

    def _control(self, mission_id: str) -> str:
        mission = self.missions.get_mission(mission_id)
        return str((mission or {}).get("status") or "unknown")

    async def _tool_guarded(self, mission_id: str, task: dict, name: str,
                            args: dict) -> str:
        """P0 reprise sans duplication : un effet secondaire (rendu, édition,
        publication, recherche longue) ne s'exécute QU'UNE fois par
        (mission, tâche, outil, args). Re-crash => rejeu du résultat mémorisé,
        pas un second rendu."""
        try:
            from gateway.agent import idem
        except ImportError:  # exécution en dehors du paquet
            from . import idem  # type: ignore
        ns = f"{mission_id}:{task.get('id') or task.get('title', 't')}"
        return await idem.guarded(ns, name, args, lambda: self.tool(name, args))

    async def _execute_task(self, mission_id: str, task: dict) -> str:
        if task.get("tool"):
            return await self._tool_guarded(mission_id, task, str(task["tool"]),
                                            dict(task.get("args") or {}))
        if task.get("prompt"):
            return await self._run_prompt(mission_id, task)
        return "Erreur: tâche sans outil ni prompt exécutable."

    async def _run_prompt(self, mission_id: str, task: dict) -> str:
        if self.llm is None:
            return "Erreur: aucun modèle branché pour exécuter une tâche-prompt."
        messages = [
            {"role": "system", "content": (
                "Tu es l'agent d'une mission durable. Utilise les outils fournis, "
                "ne simule jamais un résultat, et termine par « OK: » ou « ÉCHEC: ».")},
            {"role": "user", "content": str(task.get("prompt") or task.get("title"))},
        ]
        tools = self.tools()
        flags: dict = {"_sensitive": True}  # données de mission : jamais d'externe
        try:
            flags["_commercial"] = bool((self.missions.get_mission(mission_id) or {}).get("commercial"))
        except Exception:
            pass
        for _ in range(6):
            status, data, err = await self.llm({"model": "local", "messages": messages,
                                                "tools": tools, "stream": False,
                                                "temperature": 0.2, "max_tokens": 600,
                                                **flags})
            if err or status != 200:
                return f"Erreur: moteur: {err or status}"
            msg = (((data or {}).get("choices") or [{}])[0].get("message") or {})
            calls = msg.get("tool_calls") or []
            content = str(msg.get("content") or "")
            if not calls and self.synth:
                # Repli : nom d'outil écrit en texte par le petit modèle.
                try:
                    syn = self.synth(content, tools,
                                     str(task.get("prompt") or task.get("title") or ""))
                except Exception:
                    syn = None
                if syn and syn.get("name"):
                    calls = [{"id": str(syn.get("id") or "call_synth"), "type": "function",
                              "function": {"name": str(syn.get("name")),
                                           "arguments": json.dumps(syn.get("args") or {},
                                                                    ensure_ascii=False)}}]
            if not calls:
                return content.strip() or "(tâche sans texte)"
            messages.append({"role": "assistant", "content": msg.get("content", ""),
                             "tool_calls": calls})
            for call in calls:
                fn = (call.get("function") or {})
                name = str(fn.get("name") or "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                result = await self._tool_guarded(mission_id, task, name, args)
                self.memory.checkpoint(mission_id, {
                    "objective": (self.missions.get_mission(mission_id) or {}).get("objective"),
                    "phase": "cycle_tool", "tool": name, "args": args,
                    "last_result": str(result)[:800], "day": _day(self.now())})
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": str(result)[:6000]})
        return "(limite d'itérations atteinte)"

    async def run_cycle(self, mission_id: str, day: str = "") -> dict:
        mission = self.missions.get_mission(mission_id)
        if not mission:
            return {"status": "error", "report": "mission inconnue"}
        day = str(day or _day(self.now()))
        objective = self.missions.verify_objective(mission_id)
        if not objective.get("ok"):
            report = (f"Rapport {day} — mission {mission_id}\n"
                      f"ARRÊT : {objective.get('error')}\n"
                      "La mission est bloquée ; aucune action exécutée.")
            self._finish_cycle_existing(mission_id, day, "blocked", report)
            return {"status": "blocked", "report": report}

        cycle = self._running_cycle(mission_id, day)
        resumed = bool(cycle)
        if not cycle:
            cycle = self._new_cycle(mission_id, day)
        # Reprise : une tâche 'doing' repart de son checkpoint, sauf si elle est
        # figée depuis trop longtemps (détection de dérive).
        for task in self.missions.list_tasks(mission_id, "doing"):
            age_h = (self.now() - float(task["updated"])) / 3600.0
            if self.stuck_task_hours and age_h > self.stuck_task_hours:
                self.missions.update_task(task["id"], status="blocked",
                                          blocked_reason=f"tâche figée {age_h:.1f} h")
            else:
                self.missions.update_task(task["id"], status="todo",
                                          blocked_reason="reprise après interruption")
        self.missions.append_journal(
            mission_id, f"Cycle {day} {'repris' if resumed else 'démarré'} ({cycle['id']})")

        lines: list[str] = [f"Rapport {day} — mission {mission_id}"]
        budget = self.missions.budget_ok(mission_id, day)
        if not budget.get("ok"):
            lines.append(f"ARRÊT budget avant démarrage : {budget.get('reason')}")
            report = "\n".join(lines[:15])
            self._finish_cycle(str(cycle["id"]), "budget_exceeded", report)
            self.missions.save_report(mission_id, day, report, "budget_exceeded",
                                      str(cycle["id"]))
            return {"status": "budget_exceeded", "report": report, "cycle_id": cycle["id"]}

        plan = self.missions.build_plan(mission_id, day)
        observed = self.missions.list_metrics(mission_id, limit=10)
        experiments = [e for e in self.missions.list_experiments(mission_id) if e["status"] == "open"]
        approvals = [a for a in self.missions.list_approvals(mission_id) if a["status"] == "pending"]
        needs = [n for n in self.missions.list_needs(mission_id) if n["status"] == "open"]
        lines.append(f"Observé : {len(observed)} métrique(s) récente(s), "
                     f"{len(experiments)} expérience(s) ouverte(s), "
                     f"{len(approvals)} approbation(s) en attente, {len(needs)} besoin(s).")
        lines.append(f"Plan : {len(plan.get('items') or [])} tâche(s) prête(s).")

        done = blocked = failed = 0
        actions: list[str] = []
        status = "done"
        drift_note = ""
        try:
            while True:
                if self._control(mission_id) == "paused":
                    status = "paused"
                    lines.append("Pause demandée : cycle interrompu proprement.")
                    break
                if self._control(mission_id) == "stopped":
                    status = "stopped"
                    lines.append("Stop demandé : cycle arrêté.")
                    break
                budget = self.missions.budget_ok(mission_id, day)
                if not budget.get("ok"):
                    status = "budget_exceeded"
                    lines.append(f"ARRÊT budget : {budget.get('reason')}")
                    break
                task = self.missions.next_task(mission_id, day)
                if not task:
                    break
                self.missions.update_task(task["id"], status="doing")
                t0 = self.now()
                tool_name = str(task.get("tool") or ("prompt" if task.get("prompt") else ""))
                signature = json.dumps([tool_name, task.get("args") or task.get("prompt") or ""],
                                       ensure_ascii=False, sort_keys=True)
                self.memory.checkpoint(mission_id, {
                    "objective": mission["objective"], "plan": plan.get("items"),
                    "tasks": self.missions.list_tasks(mission_id), "phase": "task_start",
                    "task": task["title"], "day": day})
                _cap = None
                tok = None
                try:  # P1 licence : drapeau commercial de la mission, porté
                    from gateway.agent import capacity as _cap  # par le code
                    tok = _cap.set_commercial(
                        bool((self.missions.get_mission(mission_id) or {}).get("commercial")))
                except Exception:
                    _cap = None
                try:
                    result = await self._execute_task(mission_id, task)
                except CycleCrash:
                    raise
                except Exception as exc:  # noqa: BLE001
                    result = f"Erreur: {type(exc).__name__}: {exc}"
                finally:
                    if _cap is not None and tok is not None:
                        _cap.clear_commercial(tok)
                duration = max(0.0, self.now() - t0)
                self.missions.add_usage(mission_id, day, steps=1,
                                        tokens=max(1, len(result) // 4),
                                        seconds=duration,
                                        external_calls=1 if task.get("tool") else 0)
                conn = self._conn()
                try:
                    conn.execute("UPDATE cycle_runs SET steps=steps+1 WHERE id=?",
                                 (str(cycle["id"]),))
                    conn.commit()
                finally:
                    conn.close()
                self.memory.record_episode(mission_id, "task", tool_name,
                                           {"task": task["title"], "args": task.get("args")},
                                           result, duration=duration, source="cycle")
                verdict = self.missions.verify_criterion(task["success_criteria"], result,
                                                         mission_id)
                if verdict.get("ok"):
                    self.missions.update_task(task["id"], status="done", result=str(result)[:2000])
                    done += 1
                else:
                    updated = self.missions.mark_task_error(
                        task["id"], f"{verdict.get('reason')} | {str(result)[:300]}")
                    if updated["status"] == "blocked":
                        blocked += 1
                    else:
                        failed += 1
                    # La dérive ne compte que les actions SANS progrès.
                    actions.append(signature)
                self.memory.checkpoint(mission_id, {
                    "objective": mission["objective"], "plan": plan.get("items"),
                    "tasks": self.missions.list_tasks(mission_id), "phase": "task_end",
                    "task": task["title"], "day": day, "last_result": str(result)[:800]})
                if len(actions) >= self.drift_repeat and len(set(actions[-self.drift_repeat:])) == 1:
                    drift_note = (f"dérive : même action répétée {self.drift_repeat} fois "
                                  f"sans progrès ({tool_name})")
                    status = "drift"
                    lines.append(f"ARRÊT {drift_note}")
                    self.missions.set_status(mission_id, "blocked")
                    break
            lines.append(f"Exécuté : {done} faite(s), {blocked} bloquée(s), {failed} échec(s).")
            usage = self.missions.usage(mission_id, day)
            lines.append(f"Budget : pas {usage['steps']}, tokens {usage['tokens']}, "
                         f"{round(float(usage['seconds']), 1)} s, "
                         f"{usage['external_calls']} appel(s) externe(s).")
            if done or failed or blocked:
                lesson = (f"Cycle {day} : {done} tâche(s) réussie(s), {blocked} bloquée(s), "
                          f"{failed} échec(s).")
                self.memory.write_fact(lesson, source=f"cycle:{cycle['id']}",
                                       mission_id=mission_id, confidence=0.6,
                                       tags=["cycle", "lecon"], verified=True)
            consolidated = self.memory.consolidate(mission_id, 7)
            if consolidated:
                lines.append(f"Appris : {len(consolidated)} leçon(s) consolidée(s).")
            lines.append(f"Statut : {status}.")
        except CycleCrash:
            # Plantage simulé/réel : le cycle reste 'running' pour reprise exacte.
            raise
        except Exception as exc:  # noqa: BLE001
            status = "error"
            lines.append(f"Erreur de cycle : {type(exc).__name__}: {exc}")
        report = "\n".join(lines[:15])
        self._finish_cycle(str(cycle["id"]), status, report)
        self.missions.save_report(mission_id, day, report, status, str(cycle["id"]))
        self._set_scheduler_state(mission_id, last_run=self.now(), last_day=day,
                                  next_run=compute_next_run(mission["schedule"], self.now()),
                                  failures=0)
        return {"status": status, "report": report, "cycle_id": cycle["id"],
                "resumed": resumed}

    def _finish_cycle_existing(self, mission_id: str, day: str, status: str,
                               report: str) -> None:
        cycle = self._running_cycle(mission_id, day)
        if cycle:
            self._finish_cycle(str(cycle["id"]), status, report)
        self.missions.save_report(mission_id, day, report, status,
                                  str(cycle["id"]) if cycle else "")
        self._set_scheduler_state(mission_id, last_run=self.now(), last_day=day,
                                  next_run=compute_next_run(
                                      (self.missions.get_mission(mission_id) or {}).get("schedule") or {},
                                      self.now()))
