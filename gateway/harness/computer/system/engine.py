# -*- coding: utf-8 -*-
"""Moteur système (Phase 4) : exécution locale isolée par mission.

Ce que ce moteur garantit réellement :
- ``cwd`` toujours confiné dans ``runtime/harness/workspaces/<mission_id>/`` ;
- environnement reconstruit sur liste blanche (aucun secret hérité) ;
- ``shell=False`` + argv explicite (pas d'injection par chaîne) ;
- timeout dur et arrêt de l'arbre de processus ;
- plafond de sortie (stdout/stderr) et plafond mémoire surveillé ;
- historique des exécutions persisté dans le workspace (preuves relisibles).

Ce qu'il ne prétend **pas** être : une sandbox noyau ou une VM. Un programme
exécuté garde les droits du compte Windows courant. L'isolation est
« répertoire + environnement + quotas », pas un bac à sable système.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway.harness import HARNESS_DIR
from gateway.harness import events, policies

WORKSPACES = HARNESS_DIR / "workspaces"
MAX_TIMEOUT = 300.0
DEFAULT_TIMEOUT = 60.0
MAX_OUTPUT_BYTES = 200_000
MIN_FREE_MB = 500
MAX_RSS_MB = int(os.environ.get("HARNESS_MAX_RSS_MB", "2048"))
MAX_CPU_SECONDS = float(os.environ.get("HARNESS_MAX_CPU_SECONDS", "900"))
MAX_CONCURRENT = 2

_ENV_ALLOW = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "OS",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
)


class SystemEngine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active: Dict[str, Dict[str, Any]] = {}
        self._runs: Dict[str, Dict[str, Any]] = {}

    # -- helpers -----------------------------------------------------------

    def workspace(self, mission_id: str, create: bool = True) -> Path:
        mission = str(mission_id or "").strip()
        if not mission:
            raise ValueError("mission_id obligatoire pour un workspace isolé")
        safe = "".join(c for c in mission if c.isalnum() or c in "-_.")
        if not safe or safe.startswith("."):
            raise ValueError(f"mission_id invalide : {mission!r}")
        path = (WORKSPACES / safe).resolve()
        root = WORKSPACES.resolve()
        if not str(path).startswith(str(root) + os.sep) and path != root:
            raise ValueError("workspace hors du répertoire autorisé")
        if create:
            path.mkdir(parents=True, exist_ok=True)
            (path / ".harness").mkdir(exist_ok=True)
        return path

    def _resolve_inside(self, workspace: Path, relative: str) -> Path:
        """Résout un chemin relatif en refusant toute évasion (.., absolu)."""
        raw = str(relative or "").strip()
        if not raw:
            raise ValueError("chemin requis")
        candidate = Path(raw)
        if candidate.is_absolute():
            raise ValueError(f"chemin absolu refusé : {raw}")
        target = (workspace / candidate).resolve()
        if target != workspace and not str(target).startswith(str(workspace) + os.sep):
            raise ValueError(f"chemin hors workspace refusé : {raw}")
        return target

    def _env(self, workspace: Path, mission_id: str) -> Dict[str, str]:
        env = {k: os.environ[k] for k in _ENV_ALLOW if k in os.environ}
        env.update({
            "HARNESS_MISSION_ID": str(mission_id),
            "HARNESS_WORKSPACE": str(workspace),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        # Aucune variable secrète ni PYTHONPATH hérité.
        return env

    def _runs_file(self, workspace: Path) -> Path:
        return workspace / ".harness" / "runs.jsonl"

    def _persist_run(self, workspace: Path, payload: Dict[str, Any]) -> None:
        try:
            with self._runs_file(workspace).open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _kill_tree(self, pid: int) -> None:
        try:
            import psutil
            proc = psutil.Process(pid)
            for child in proc.children(recursive=True):
                try:
                    child.kill()
                except Exception:
                    pass
            proc.kill()
            return
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15, check=False)
            except Exception:
                pass
        else:
            try:
                os.kill(pid, 9)
            except Exception:
                pass

    # -- statut ------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        try:
            import psutil
            psutil_ok = True
        except Exception:
            psutil_ok = False
        with self._lock:
            active = list(self._active.values())
        free_mb = None
        try:
            import shutil
            free_mb = round(shutil.disk_usage(str(WORKSPACES if WORKSPACES.exists()
                                                 else HARNESS_DIR)).free / 1048576.0, 1)
        except Exception:
            pass
        return {
            "ok": True,
            "phase": 4,
            "state": "active",
            "workspaces": str(WORKSPACES),
            "active_runs": len(active),
            "active": active,
            "limits": {"max_concurrent": MAX_CONCURRENT, "max_timeout_s": MAX_TIMEOUT,
                       "max_output_bytes": MAX_OUTPUT_BYTES, "max_rss_mb": MAX_RSS_MB,
                       "max_cpu_seconds": MAX_CPU_SECONDS,
                       "min_free_mb": MIN_FREE_MB},
            "psutil": psutil_ok,
            "free_mb": free_mb,
            "isolation": ("répertoire + environnement + quotas ; "
                          "pas une sandbox noyau (mêmes droits Windows que la gateway)"),
        }

    def info(self, mission_id: str) -> Dict[str, Any]:
        workspace = self.workspace(mission_id)
        files = []
        for item in sorted(workspace.rglob("*")):
            if ".harness" in item.parts:
                continue
            try:
                files.append({"path": item.relative_to(workspace).as_posix(),
                              "size": item.stat().st_size,
                              "dir": item.is_dir()})
            except Exception:
                continue
        return {"ok": True, "mission_id": mission_id, "workspace": str(workspace),
                "files": files[:500], "count": len(files)}

    # -- fichiers (confinés au workspace) ----------------------------------

    def write_file(self, mission_id: str, path: str, content: str,
                   append: bool = False) -> Dict[str, Any]:
        workspace = self.workspace(mission_id)
        target = self._resolve_inside(workspace, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8", newline="\n") as handle:
            handle.write(str(content))
        info = events.record_artifact(target, "workspace_file", mission_id)
        events.record("WORKSPACE_FILE_WRITTEN", mission_id=mission_id, status="ok",
                      detail=f"{target.relative_to(workspace).as_posix()} "
                             f"({target.stat().st_size} o)")
        return {"ok": True, "path": target.relative_to(workspace).as_posix(),
                "absolute": str(target), "size": info.get("size"),
                "sha256": info.get("sha256")}

    def read_file(self, mission_id: str, path: str, limit: int = 100_000) -> Dict[str, Any]:
        workspace = self.workspace(mission_id)
        target = self._resolve_inside(workspace, path)
        if not target.is_file():
            return {"ok": False, "error": f"fichier introuvable : {path}"}
        text = target.read_text(encoding="utf-8", errors="replace")
        return {"ok": True, "path": path, "content": text[:limit],
                "length": len(text), "truncated": len(text) > limit}

    def list_files(self, mission_id: str, subdir: str = "") -> Dict[str, Any]:
        workspace = self.workspace(mission_id)
        base = self._resolve_inside(workspace, subdir) if subdir else workspace
        if not base.is_dir():
            return {"ok": False, "error": f"répertoire introuvable : {subdir}"}
        items = []
        for entry in sorted(base.iterdir()):
            if entry.name == ".harness":
                continue
            try:
                items.append({"name": entry.name,
                              "path": entry.relative_to(workspace).as_posix(),
                              "dir": entry.is_dir(),
                              "size": 0 if entry.is_dir() else entry.stat().st_size})
            except Exception:
                continue
        return {"ok": True, "path": subdir or ".", "count": len(items), "entries": items}

    # -- exécution ---------------------------------------------------------

    def run(self, mission_id: str, cmd: str, timeout: float = DEFAULT_TIMEOUT,
            cwd: str = "", note: str = "") -> Dict[str, Any]:
        text = str(cmd or "").strip()
        if not text:
            return {"ok": False, "error": "commande vide"}
        verdict, reason = policies.command_verdict(text)
        if verdict == "denied":
            events.record("SYSTEM_EXEC_REFUSED", mission_id=mission_id, status="denied",
                          detail=f"{text[:200]} — {reason}")
            return {"ok": False, "error": f"commande refusée : {reason}",
                    "decision": "denied"}

        workspace = self.workspace(mission_id)
        workdir = self._resolve_inside(workspace, cwd) if cwd else workspace
        if not workdir.is_dir():
            return {"ok": False, "error": f"cwd inexistant : {cwd}"}

        # Quotas globaux et par mission.
        with self._lock:
            if len(self._active) >= MAX_CONCURRENT:
                return {"ok": False,
                        "error": f"quota : {MAX_CONCURRENT} exécutions simultanées maximum",
                        "active": list(self._active.keys())}
            if any(slot["mission_id"] == mission_id for slot in self._active.values()):
                return {"ok": False,
                        "error": f"quota : une exécution est déjà active pour {mission_id}"}
        try:
            import shutil
            free_mb = shutil.disk_usage(str(workspace)).free / 1048576.0
            if free_mb < MIN_FREE_MB:
                return {"ok": False,
                        "error": f"quota disque : {free_mb:.0f} Mo libres < {MIN_FREE_MB} Mo"}
        except Exception:
            pass

        budget = max(1.0, min(float(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
        run_id = "run_" + uuid.uuid4().hex[:12]
        argv = self._argv(text)
        if argv is None:
            return {"ok": False, "error": "commande non exécutable sans shell"}

        env = self._env(workspace, mission_id)
        creationflags = 0x00000200 if sys.platform == "win32" else 0  # NEW_PROCESS_GROUP
        started = time.time()
        events.record("SYSTEM_EXEC_STARTED", mission_id=mission_id, status="ok",
                      detail=f"{run_id}: {' '.join(argv)[:300]}")
        with self._lock:
            self._active[run_id] = {"run_id": run_id, "mission_id": mission_id,
                                    "cmd": text[:300], "started": started}

        try:
            proc = subprocess.Popen(
                argv, cwd=str(workdir), env=env, shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, creationflags=creationflags)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._active.pop(run_id, None)
            events.record("SYSTEM_EXEC_FAILED", mission_id=mission_id, status="error",
                          detail=f"{run_id}: {type(exc).__name__}: {exc}")
            return {"ok": False, "run_id": run_id,
                    "error": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self._active[run_id]["pid"] = proc.pid

        out_buf: List[bytes] = []
        err_buf: List[bytes] = []
        out_size = [0]
        err_size = [0]

        def _drain(stream, buf, counter) -> None:
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    if counter[0] < MAX_OUTPUT_BYTES:
                        room = MAX_OUTPUT_BYTES - counter[0]
                        kept = chunk[:room]
                        buf.append(kept)
                        counter[0] += len(kept)
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        readers = [threading.Thread(target=_drain, args=(proc.stdout, out_buf, out_size),
                                    daemon=True),
                   threading.Thread(target=_drain, args=(proc.stderr, err_buf, err_size),
                                    daemon=True)]
        for thread in readers:
            thread.start()

        mem_peak = 0.0
        cpu_peak = 0.0
        timed_out = False
        quota_exceeded = False
        quota_kind = ""
        poller = None
        try:
            import psutil
            poller = psutil.Process(proc.pid)
        except Exception:
            poller = None

        try:
            while proc.poll() is None:
                elapsed = time.time() - started
                if elapsed > budget:
                    timed_out = True
                    self._kill_tree(proc.pid)
                    break
                if poller is not None:
                    try:
                        rss_mb = poller.memory_info().rss / 1048576.0
                        mem_peak = max(mem_peak, rss_mb)
                        if rss_mb > MAX_RSS_MB:
                            quota_exceeded = True
                            quota_kind = "rss"
                            self._kill_tree(proc.pid)
                            break
                        cpu_time = poller.cpu_times()
                        used_cpu = float(cpu_time.user + cpu_time.system)
                        cpu_peak = max(cpu_peak, used_cpu)
                        if used_cpu > MAX_CPU_SECONDS:
                            quota_exceeded = True
                            quota_kind = "cpu"
                            self._kill_tree(proc.pid)
                            break
                    except Exception:
                        pass
                time.sleep(0.15)
        finally:
            try:
                proc.wait(timeout=5)
            except Exception:
                self._kill_tree(proc.pid)
            for thread in readers:
                thread.join(timeout=5)
            with self._lock:
                self._active.pop(run_id, None)

        duration = round(time.time() - started, 2)
        stdout = b"".join(out_buf).decode("utf-8", "replace")
        stderr = b"".join(err_buf).decode("utf-8", "replace")
        returncode = proc.returncode
        ok = (returncode == 0) and not timed_out and not quota_exceeded

        payload = {
            "ok": ok,
            "run_id": run_id,
            "mission_id": mission_id,
            "cmd": text,
            "argv": argv,
            "cwd": str(workdir),
            "pid": proc.pid,
            "returncode": returncode,
            "duration_s": duration,
            "timed_out": timed_out,
            "quota_exceeded": quota_exceeded,
            "quota_kind": quota_kind,
            "memory_peak_mb": round(mem_peak, 1),
            "cpu_seconds": round(cpu_peak, 2),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_bytes": out_size[0],
            "stderr_bytes": err_size[0],
            "output_truncated": (out_size[0] >= MAX_OUTPUT_BYTES
                                 or err_size[0] >= MAX_OUTPUT_BYTES),
            "note": note,
            "ts": time.time(),
        }
        if timed_out:
            payload["error"] = f"timeout après {budget:.0f}s — processus arrêté"
        elif quota_exceeded:
            if quota_kind == "cpu":
                payload["error"] = (f"quota CPU dépassé (> {MAX_CPU_SECONDS:.0f}s de CPU) "
                                    "— processus arrêté")
            else:
                payload["error"] = (f"quota mémoire dépassé (> {MAX_RSS_MB} Mo) "
                                    "— processus arrêté")

        self._persist_run(workspace, {k: payload[k] for k in
                                      ("run_id", "cmd", "returncode", "duration_s",
                                       "timed_out", "quota_exceeded", "ts")})
        with self._lock:
            self._runs[run_id] = payload

        event_type = ("SYSTEM_EXEC_COMPLETED" if ok else "SYSTEM_EXEC_FAILED")
        events.record(event_type, mission_id=mission_id, status="ok" if ok else "error",
                      detail=f"{run_id} rc={returncode} {duration}s "
                             f"mémoire={payload['memory_peak_mb']}Mo")
        return payload

    def _argv(self, text: str) -> Optional[List[str]]:
        """Découpe l'argv. Les guillemets sont respectés ; le shell reste désactivé."""
        import shlex
        try:
            argv = shlex.split(text, posix=False)
        except ValueError:
            return None
        if not argv:
            return None
        cleaned = []
        for part in argv:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
                part = part[1:-1]
            cleaned.append(part)
        return cleaned

    def runs(self, mission_id: str, limit: int = 20) -> Dict[str, Any]:
        with self._lock:
            items = [dict(r) for r in self._runs.values() if r["mission_id"] == mission_id]
        items.sort(key=lambda r: r["ts"], reverse=True)
        for item in items:
            for field in ("stdout", "stderr"):
                text = str(item.get(field) or "")
                if len(text) > 2000:
                    item[field] = text[:2000] + "…[tronqué]"
        return {"ok": True, "count": len(items), "runs": items[:max(1, int(limit))]}

    def kill(self, mission_id: str, pid: int = 0, run_id: str = "") -> Dict[str, Any]:
        """Arrête un processus lancé par CETTE mission uniquement."""
        target_pid = int(pid or 0)
        if run_id:
            with self._lock:
                run = self._runs.get(run_id)
            if run is None or run["mission_id"] != mission_id:
                return {"ok": False, "error": "exécution inconnue pour cette mission"}
            target_pid = int(run.get("pid") or 0)
        if not target_pid:
            return {"ok": False, "error": "pid requis"}
        # Le pid doit appartenir à une exécution de la mission (pas au hasard).
        owned = False
        with self._lock:
            for slot in self._active.values():
                if (slot["mission_id"] == mission_id
                        and int(slot.get("pid") or 0) == target_pid):
                    owned = True
            for run in self._runs.values():
                if run["mission_id"] == mission_id and int(run.get("pid") or 0) == target_pid:
                    owned = True
        if not owned:
            return {"ok": False,
                    "error": "refusé : ce pid n'appartient pas à une exécution de la mission"}
        self._kill_tree(target_pid)
        events.record("SYSTEM_PROCESS_KILLED", mission_id=mission_id, status="ok",
                      detail=f"pid {target_pid}")
        return {"ok": True, "pid": target_pid, "killed": True}


engine = SystemEngine()
