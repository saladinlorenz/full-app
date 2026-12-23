# -*- coding: utf-8 -*-
"""Moteur bureau Windows réel : UI Automation + entrées souris/clavier natives.

Aucune émulation d'écran : les fenêtres listées viennent de l'arbre UIA réel,
les clics passent par `user32` (SetCursorPos / mouse_event), la frappe par
`SendInput` en mode Unicode, et les captures par `PIL.ImageGrab`.

Toutes les méthodes sont synchrones et exécutées dans un thread unique dédié
(COM/UIA est plus stable avec un seul thread propriétaire).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway.harness import HARNESS_DIR
from gateway.harness import events

SCREENSHOT_DIR = HARNESS_DIR / "desktop_screenshots"

_user32 = ctypes.windll.user32 if sys.platform == "win32" else None
try:  # DPI réelle (sinon les coordonnées sont fausses sur écrans mis à l'échelle)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class DesktopUnavailable(RuntimeError):
    pass


# Applications autorisées sans approbation (bénignes, préinstallées Windows).
LAUNCH_ALLOWLIST = {
    "notepad": "notepad.exe",
    "notepad++": "notepad++.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "mspaint": "mspaint.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "wordpad": "write.exe",
    "snippingtool": "snippingtool.exe",
    "magnify": "magnify.exe",
}


class DesktopSession:
    """Session bureau isolée par mission : PIDs lancés, fenêtres suivies, actions."""

    def __init__(self, session_id: str, mission_id: str) -> None:
        self.session_id = session_id
        self.mission_id = mission_id
        self.created = time.time()
        self.pids: List[int] = []
        self.windows: List[Dict[str, Any]] = []
        self.actions: List[Dict[str, Any]] = []
        self.state = "ACTIVE"

    def public(self) -> Dict[str, Any]:
        return {"session_id": self.session_id, "mission_id": self.mission_id,
                "state": self.state, "created": self.created,
                "pids": list(self.pids), "windows": list(self.windows),
                "actions": len(self.actions)}


class DesktopEngine:
    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1,
                                            thread_name_prefix="harness-desktop")
        self._lock = threading.RLock()
        self._uia = None
        self._last_error: Optional[str] = None
        self._sessions: Dict[str, DesktopSession] = {}

    # -- infrastructure -----------------------------------------------------

    def _run(self, fn, *a, **kw):
        future = self._executor.submit(fn, *a, **kw)
        return future.result(timeout=120)

    def _auto(self):
        if self._uia is None:
            if sys.platform != "win32":
                raise DesktopUnavailable("le moteur bureau exige Windows")
            import uiautomation as auto
            self._uia = auto
        return self._uia

    # -- observation --------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        def _inner() -> Dict[str, Any]:
            info: Dict[str, Any] = {"ok": True, "platform": sys.platform,
                                    "screenshots": str(SCREENSHOT_DIR)}
            try:
                auto = self._auto()
                info["uiautomation"] = True
                info["version"] = getattr(auto, "VERSION", None) or getattr(auto, "__version__", None)
            except Exception as exc:  # noqa: BLE001
                info["uiautomation"] = False
                info["error"] = str(exc)[:300]
                return info
            try:
                info["screen"] = {"width": _user32.GetSystemMetrics(0),
                                  "height": _user32.GetSystemMetrics(1)}
                info["virtual_screen"] = {"width": _user32.GetSystemMetrics(78),
                                          "height": _user32.GetSystemMetrics(79)}
            except Exception:
                pass
            try:
                fg = auto.GetForegroundControl()
                info["foreground"] = {"name": fg.Name, "class": fg.ClassName,
                                      "process_id": fg.ProcessId,
                                      "control_type": fg.ControlTypeName}
            except Exception as exc:  # noqa: BLE001
                info["foreground_error"] = str(exc)[:200]
            try:
                info["window_count"] = len(self._list_windows_inner(auto))
            except Exception:
                pass
            return info
        return self._run(_inner)

    def _list_windows_inner(self, auto) -> List[Dict[str, Any]]:
        root = auto.GetRootControl()
        out: List[Dict[str, Any]] = []
        for child in root.GetChildren():
            try:
                rect = child.BoundingRectangle
                if rect.width() <= 0 or rect.height() <= 0:
                    continue
                out.append({
                    "title": child.Name,
                    "class": child.ClassName,
                    "control_type": child.ControlTypeName,
                    "process_id": child.ProcessId,
                    "handle": child.NativeWindowHandle,
                    "rect": {"left": rect.left, "top": rect.top,
                             "width": rect.width(), "height": rect.height()},
                    "enabled": bool(child.IsEnabled),
                    "offscreen": bool(child.IsOffscreen),
                })
            except Exception:
                continue
        return out

    def list_windows(self) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            windows = self._list_windows_inner(auto)
            events.record("DESKTOP_OBSERVED", status="ok",
                          detail=f"{len(windows)} fenêtres")
            return {"ok": True, "count": len(windows), "windows": windows}
        return self._run(_inner)

    def active_window(self) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            fg = auto.GetForegroundControl()
            rect = fg.BoundingRectangle
            return {"ok": True, "title": fg.Name, "class": fg.ClassName,
                    "process_id": fg.ProcessId,
                    "control_type": fg.ControlTypeName,
                    "handle": fg.NativeWindowHandle,
                    "rect": {"left": rect.left, "top": rect.top,
                             "width": rect.width(), "height": rect.height()}}
        return self._run(_inner)

    def _find_window(self, auto, title: str = "", process_id: int = 0,
                     handle: int = 0):
        root = auto.GetRootControl()
        for child in root.GetChildren():
            try:
                if handle and int(child.NativeWindowHandle) == int(handle):
                    return child
                if process_id and int(child.ProcessId) == int(process_id):
                    return child
                if title and title.lower() in (child.Name or "").lower():
                    return child
            except Exception:
                continue
        return None

    def focus_window(self, title: str = "", process_id: int = 0,
                     handle: int = 0) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            win = self._find_window(auto, title, process_id, handle)
            if win is None:
                return {"ok": False, "error": "fenêtre introuvable"}
            win.SetFocus()
            try:
                win.SetActive()
            except Exception:
                pass
            time.sleep(0.15)
            return {"ok": True, "title": win.Name, "handle": win.NativeWindowHandle}
        return self._run(_inner)

    def element_tree(self, title: str = "", depth: int = 3, max_nodes: int = 300) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            win = self._find_window(auto, title) if title else auto.GetForegroundControl()
            if win is None:
                return {"ok": False, "error": "fenêtre introuvable"}
            nodes: List[Dict[str, Any]] = []

            def walk(ctrl, level: int) -> None:
                if len(nodes) >= max_nodes or level > depth:
                    return
                try:
                    rect = ctrl.BoundingRectangle
                    nodes.append({"level": level, "name": ctrl.Name,
                                  "control_type": ctrl.ControlTypeName,
                                  "class": ctrl.ClassName,
                                  "automation_id": ctrl.AutomationId,
                                  "enabled": bool(ctrl.IsEnabled),
                                  "offscreen": bool(ctrl.IsOffscreen),
                                  "rect": {"left": rect.left, "top": rect.top,
                                           "width": rect.width(), "height": rect.height()}})
                    if level == depth:
                        return
                    for child in ctrl.GetChildren():
                        walk(child, level + 1)
                except Exception:
                    return

            walk(win, 0)
            events.record("DESKTOP_OBSERVED", status="ok",
                          detail=f"arbre UIA {win.Name}: {len(nodes)} nœuds")
            return {"ok": True, "window": win.Name, "count": len(nodes), "nodes": nodes,
                    "truncated": len(nodes) >= max_nodes}
        return self._run(_inner)

    # -- captures -----------------------------------------------------------

    def screenshot(self, name: str = "", mission_id: str = "",
                   region: Optional[dict] = None) -> Dict[str, Any]:
        def _inner():
            from PIL import ImageGrab
            folder = SCREENSHOT_DIR / (mission_id or "session")
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / ((name or f"desktop_{int(time.time())}") + ".png")
            box = None
            if isinstance(region, dict):
                box = (int(region.get("left", 0)), int(region.get("top", 0)),
                       int(region.get("left", 0)) + int(region.get("width", 0)),
                       int(region.get("top", 0)) + int(region.get("height", 0)))
            image = ImageGrab.grab(bbox=box, all_screens=True)
            image.save(str(target))
            info = events.record_artifact(target, "desktop_screenshot", mission_id)
            events.record("DESKTOP_SCREENSHOT", mission_id=mission_id, status="ok",
                          detail=f"{target} ({image.width}x{image.height})")
            return {"ok": True, "path": str(target), "width": image.width,
                    "height": image.height, "size": info.get("size"),
                    "sha256": info.get("sha256")}
        return self._run(_inner)

    # -- entrées souris/clavier --------------------------------------------

    MOUSEEVENTF = {"left": 0x0002, "right": 0x0008, "middle": 0x0020}
    MOUSEEVENTF_UP = {"left": 0x0004, "right": 0x0010, "middle": 0x0040}

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> Dict[str, Any]:
        def _inner():
            button = (button or "left").lower()
            if button not in self.MOUSEEVENTF:
                return {"ok": False, "error": f"bouton inconnu : {button}"}
            _user32.SetCursorPos(int(x), int(y))
            time.sleep(0.05)
            for _ in range(max(1, min(int(clicks), 3))):
                _user32.mouse_event(self.MOUSEEVENTF[button], 0, 0, 0, 0)
                _user32.mouse_event(self.MOUSEEVENTF_UP[button], 0, 0, 0, 0)
                time.sleep(0.06)
            pos = wt.POINT()
            _user32.GetCursorPos(ctypes.byref(pos))
            events.record("DESKTOP_INPUT", status="ok",
                          detail=f"click {button} x{clicks} at ({x},{y})")
            return {"ok": True, "action": "click", "button": button, "clicks": clicks,
                    "cursor": {"x": pos.x, "y": pos.y}}
        return self._run(_inner)

    def type_text(self, text: str, interval_ms: int = 10) -> Dict[str, Any]:
        def _inner():
            if not text:
                return {"ok": False, "error": "texte vide"}
            # SendInput en mode Unicode : gère accents et alphabets non latins.
            KEYEVENTF_UNICODE, KEYEVENTF_KEYUP = 0x0004, 0x0002

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD),
                            ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                            ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]

            class INPUT(ctypes.Structure):
                class _I(ctypes.Union):
                    _fields_ = [("ki", KEYBDINPUT)]
                _anonymous_ = ("_i",)
                _fields_ = [("type", wt.DWORD), ("_i", _I)]

            sent = 0
            for ch in str(text):
                for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                    inp = INPUT(type=1)
                    inp.ki = KEYBDINPUT(0, ord(ch), flags, 0, None)
                    if _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
                        return {"ok": False, "error": "SendInput a refusé la frappe",
                                "sent": sent}
                    sent += 1
                if interval_ms:
                    time.sleep(max(0, interval_ms) / 1000.0)
            events.record("DESKTOP_INPUT", status="ok",
                          detail=f"type {len(str(text))} caractères")
            return {"ok": True, "action": "type", "characters": len(str(text))}
        return self._run(_inner)

    _VK = {
        "enter": 0x0D, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
        "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
        "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    }

    def press_key(self, keys: str) -> Dict[str, Any]:
        def _inner():
            parts = [p.strip().lower() for p in str(keys or "").replace("+", " ").split()]
            if not parts:
                return {"ok": False, "error": "touche vide"}
            codes = []
            for part in parts:
                code = self._VK.get(part)
                if code is None and len(part) == 1:
                    code = _user32.VkKeyScanW(ord(part.upper())) & 0xFF
                if code is None:
                    return {"ok": False, "error": f"touche inconnue : {part}"}
                codes.append(code)
            KEYEVENTF_KEYUP = 0x0002
            for code in codes:
                _user32.keybd_event(code, 0, 0, 0)
            for code in reversed(codes):
                _user32.keybd_event(code, 0, KEYEVENTF_KEYUP, 0)
            events.record("DESKTOP_INPUT", status="ok", detail=f"key {keys}")
            return {"ok": True, "action": "press", "keys": keys}
        return self._run(_inner)

    def click_element(self, name: str = "", control_type: str = "",
                      window_title: str = "", index: int = 0) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            root = self._find_window(auto, window_title) if window_title else auto.GetRootControl()
            if root is None:
                return {"ok": False, "error": "fenêtre introuvable"}

            def norm_type(value: str) -> str:
                text = str(value or "").strip().lower()
                return text[:-7] if text.endswith("control") else text

            def match(node) -> bool:
                try:
                    ok_name = not name or name.lower() in (node.Name or "").lower()
                    ok_type = (not control_type
                               or norm_type(node.ControlTypeName) == norm_type(control_type))
                    return ok_name and ok_type
                except Exception:
                    return False

            found = []

            def walk(node, level=0):
                if level > 14 or len(found) > 50:
                    return
                if level > 0 and match(node):
                    found.append(node)
                    return
                try:
                    children = node.GetChildren()
                except Exception:
                    return
                for child in children:
                    walk(child, level + 1)

            walk(root)
            if not found:
                return {"ok": False, "error": "élément introuvable",
                        "searched": {"name": name, "control_type": control_type}}
            target = found[min(int(index), len(found) - 1)]
            target.SetFocus()
            time.sleep(0.05)
            target.Click(simulateMove=False)
            time.sleep(0.15)
            events.record("DESKTOP_INPUT", status="ok",
                          detail=f"click_element {name or control_type}")
            return {"ok": True, "action": "click_element", "name": target.Name,
                    "control_type": target.ControlTypeName,
                    "matched": len(found)}
        return self._run(_inner)

    def wait_for_window(self, title: str, timeout: float = 15.0) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            deadline = time.time() + max(0.5, float(timeout))
            while time.time() < deadline:
                win = self._find_window(auto, title)
                if win is not None:
                    return {"ok": True, "title": win.Name,
                            "handle": win.NativeWindowHandle,
                            "waited_s": round(float(timeout) - (deadline - time.time()), 2)}
                time.sleep(0.25)
            return {"ok": False, "error": f"fenêtre '{title}' absente après {timeout}s"}
        return self._run(_inner)

    # Libellés de boutons « abandonner les modifications » selon la langue.
    DISCARD_BUTTONS = (
        "ne pas enregistrer", "don't save", "no guardar", "nicht speichern",
        "non salvare", "no save", "no", "non",
    )

    def _click_dialog_button(self, auto, pid: int, labels) -> Optional[str]:
        """Cherche un bouton de dialogue appartenant au PID et clique dessus."""
        for win in auto.GetRootControl().GetChildren():
            try:
                if pid and int(win.ProcessId) != int(pid):
                    continue
            except Exception:
                continue

            def walk(node, level=0):
                if level > 10:
                    return None
                try:
                    children = node.GetChildren()
                except Exception:
                    return None
                for child in children:
                    try:
                        if child.ControlTypeName == "ButtonControl":
                            text = (child.Name or "").strip().lower()
                            if text and any(label in text for label in labels):
                                child.SetFocus()
                                time.sleep(0.05)
                                child.Click(simulateMove=False)
                                return child.Name
                    except Exception:
                        pass
                    found = walk(child, level + 1)
                    if found:
                        return found
                return None

            clicked = walk(win, 0)
            if clicked:
                return clicked
        return None

    def close_window(self, title: str = "", handle: int = 0,
                     discard: bool = True, timeout: float = 8.0) -> Dict[str, Any]:
        """Ferme une fenêtre et gère les dialogues de confirmation.

        Vérification finale par handle réel (IsWindow) : le titre peut changer
        (« * » non enregistré) et ne prouve rien.
        """
        def _inner():
            auto = self._auto()
            win = self._find_window(auto, title, handle=handle)
            if win is None:
                return {"ok": False, "error": "fenêtre introuvable"}
            pid = int(win.ProcessId or 0)
            hwnd = int(win.NativeWindowHandle or handle or 0)
            if not hwnd:
                return {"ok": False, "error": "handle de fenêtre absent"}
            WM_CLOSE = 0x0010
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            deadline = time.time() + max(1.0, float(timeout))
            dialog_handled = ""
            reclose = 0
            while time.time() < deadline:
                if not _user32.IsWindow(hwnd):
                    events.record("DESKTOP_INPUT", status="ok",
                                  detail=f"close {title or hwnd} (IsWindow=false)")
                    return {"ok": True, "action": "close_window",
                            "handle": hwnd, "verified": True,
                            "dialog_handled": dialog_handled}
                if discard and not dialog_handled:
                    clicked = self._click_dialog_button(auto, pid,
                                                        self.DISCARD_BUTTONS)
                    if clicked:
                        dialog_handled = clicked
                        events.record("DESKTOP_DIALOG", status="ok",
                                      detail=f"dialogue fermé via '{clicked}'")
                elif discard and dialog_handled and reclose < 2:
                    # Le dialogue vient d'être traité : on relance la fermeture
                    # une fois, sans jamais boucler indéfiniment.
                    time.sleep(0.4)
                    if _user32.IsWindow(hwnd):
                        _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                        reclose += 1
                time.sleep(0.2)
            still = bool(_user32.IsWindow(hwnd))
            proc_alive = True
            try:
                import psutil
                proc_alive = psutil.pid_exists(pid) and psutil.Process(pid).is_running()
            except Exception:
                proc_alive = still
            verified = (not still) or (not proc_alive)
            return {"ok": True, "action": "close_window", "handle": hwnd,
                    "verified": verified, "dialog_handled": dialog_handled,
                    "window_present": still, "process_alive": proc_alive,
                    "warning": ("fenêtre encore présente" if still and not verified
                                else "")}
        return self._run(_inner)

    def move_window(self, title: str, x: int, y: int,
                    width: int = 0, height: int = 0) -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            win = self._find_window(auto, title)
            if win is None:
                return {"ok": False, "error": "fenêtre introuvable"}
            hwnd = int(win.NativeWindowHandle or 0)
            if not hwnd:
                return {"ok": False, "error": "handle de fenêtre absent"}
            SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
            _user32.MoveWindow(hwnd, int(x), int(y),
                               int(width) or 900, int(height) or 600, True)
            return {"ok": True, "action": "move_window", "title": win.Name,
                    "rect": {"x": x, "y": y, "width": width, "height": height}}
        return self._run(_inner)

    def list_processes(self, limit: int = 40) -> Dict[str, Any]:
        def _inner():
            try:
                import psutil
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"psutil indisponible : {exc}"}
            rows = []
            for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
                try:
                    info = proc.info
                    rows.append({"pid": info["pid"], "name": info["name"],
                                 "rss_mb": round((info["memory_info"].rss if info["memory_info"] else 0) / 1048576.0, 1)})
                except Exception:
                    continue
            rows.sort(key=lambda r: r["rss_mb"], reverse=True)
            return {"ok": True, "count": len(rows), "processes": rows[:int(limit)]}
        return self._run(_inner)


    # -- sessions par mission ----------------------------------------------

    def open_session(self, mission_id: str) -> Dict[str, Any]:
        mission_id = str(mission_id or "").strip()
        if not mission_id:
            return {"ok": False, "error": "mission_id requis"}
        with self._lock:
            session = self._sessions.get(mission_id)
            if session is None or session.state != "ACTIVE":
                import uuid
                session = DesktopSession("ds_" + uuid.uuid4().hex[:12], mission_id)
                self._sessions[mission_id] = session
                events.record("DESKTOP_SESSION_OPENED", mission_id=mission_id,
                              session_id=session.session_id, status="ok")
            return {"ok": True, **session.public()}

    def session_for(self, mission_id: str) -> Optional[DesktopSession]:
        return self._sessions.get(str(mission_id or ""))

    def list_sessions(self, mission_id: str = "") -> Dict[str, Any]:
        items = [s.public() for m, s in self._sessions.items()
                 if not mission_id or m == mission_id]
        return {"ok": True, "count": len(items), "sessions": items}

    def _note(self, mission_id: str, action: str, detail: str,
              pid: int = 0, window: str = "") -> None:
        session = self._sessions.get(str(mission_id or ""))
        if session is not None:
            session.actions.append({"ts": time.time(), "action": action,
                                    "detail": detail[:300]})
            if pid and pid not in session.pids:
                session.pids.append(int(pid))
            if window and not any(w.get("title") == window for w in session.windows):
                session.windows.append({"title": window, "ts": time.time()})

    def close_session(self, mission_id: str, terminate: bool = True) -> Dict[str, Any]:
        """Ferme proprement une session : termine UNIQUEMENT les PIDs qu'elle a lancés."""
        session = self._sessions.get(str(mission_id or ""))
        if session is None:
            return {"ok": False, "error": "session bureau inconnue"}
        terminated, failures = [], []
        if terminate:
            try:
                import psutil
                for pid in list(session.pids):
                    try:
                        proc = psutil.Process(pid)
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            proc.kill()
                        terminated.append(pid)
                    except Exception as exc:  # noqa: BLE001
                        failures.append({"pid": pid, "error": str(exc)[:120]})
            except Exception as exc:  # noqa: BLE001
                failures.append({"psutil": str(exc)[:200]})
        session.state = "CLOSED"
        events.record("DESKTOP_SESSION_CLOSED", mission_id=mission_id,
                      session_id=session.session_id, status="ok",
                      detail=f"pids terminés: {terminated}")
        return {"ok": True, "session_id": session.session_id,
                "terminated_pids": terminated, "failures": failures,
                "state": session.state}

    def launch(self, app: str, args: Optional[str] = None,
               mission_id: str = "", wait_title: str = "",
               timeout: float = 20.0) -> Dict[str, Any]:
        """Lance une application réelle, enregistre son PID, attend sa fenêtre."""
        def _inner():
            import subprocess
            name = str(app or "").strip()
            if not name:
                return {"ok": False, "error": "application requise"}
            key = name.lower().endswith(".exe") and name.lower()[:-4] or name.lower()
            executable = LAUNCH_ALLOWLIST.get(key)
            if executable is None:
                # Hors liste blanche : chemin absolu d'un exécutable existant requis.
                candidate = Path(name)
                if not candidate.is_file():
                    return {"ok": False, "error": f"application non autorisée : {name}",
                            "allowlist": sorted(LAUNCH_ALLOWLIST)}
                executable = str(candidate)
            before = time.time()
            cmd = [executable] + ([str(args)] if args else [])
            proc = subprocess.Popen(cmd, shell=False)
            self._note(mission_id, "launch", f"{executable} pid={proc.pid}", pid=proc.pid)
            events.record("DESKTOP_APP_LAUNCHED", mission_id=mission_id, status="ok",
                          detail=f"{executable} pid={proc.pid}")
            # Attente réelle de la fenêtre (pas un sleep aveugle).
            auto = self._auto()
            deadline = time.time() + max(1.0, float(timeout))
            window = None
            while time.time() < deadline:
                for win in self._list_windows_inner(auto):
                    if int(win.get("process_id") or 0) == proc.pid or (
                            wait_title and wait_title.lower() in (win.get("title") or "").lower()):
                        window = win
                        break
                if window is not None:
                    break
                time.sleep(0.25)
            elapsed = round(time.time() - before, 2)
            if window is None:
                return {"ok": False, "error": "application lancée mais fenêtre non détectée",
                        "pid": proc.pid, "waited_s": elapsed}
            self._note(mission_id, "window", window.get("title") or "",
                       pid=proc.pid, window=window.get("title") or "")
            return {"ok": True, "pid": proc.pid, "executable": executable,
                    "window": window, "launch_s": elapsed,
                    "session": (self._sessions.get(mission_id).public()
                                if self._sessions.get(mission_id) else None)}
        return self._run(_inner)

    # -- interactions structurées + observation ----------------------------

    def _find_control(self, auto, window_title: str, name: str = "",
                      control_type: str = "", automation_id: str = "",
                      max_depth: int = 14):
        root = self._find_window(auto, window_title) if window_title else auto.GetForegroundControl()

        def norm_type(value: str) -> str:
            # uiautomation expose « EditControl », les schémas « Edit ».
            text = str(value or "").strip().lower()
            return text[:-7] if text.endswith("control") else text

        def match(node) -> bool:
            try:
                ok_name = not name or name.lower() in (node.Name or "").lower()
                ok_type = (not control_type
                           or norm_type(node.ControlTypeName) == norm_type(control_type))
                ok_id = not automation_id or node.AutomationId == automation_id
                return ok_name and ok_type and ok_id
            except Exception:
                return False

        def walk(node, level=0):
            if level > max_depth:
                return None
            if level > 0 and match(node):
                return node
            try:
                children = node.GetChildren()
            except Exception:
                return None
            for child in children:
                found = walk(child, level + 1)
                if found is not None:
                    return found
            return None

        if root is None:
            return None
        return walk(root)

    def get_element(self, window_title: str, name: str = "", control_type: str = "",
                    automation_id: str = "") -> Dict[str, Any]:
        def _inner():
            auto = self._auto()
            ctrl = self._find_control(auto, window_title, name, control_type, automation_id)
            if ctrl is None:
                return {"ok": False, "error": "élément introuvable"}
            value = ""
            try:
                pattern = ctrl.GetValuePattern()
                value = pattern.Value or ""
            except Exception:
                try:
                    value = ctrl.GetTextPattern().DocumentRange.GetText(-1) or ""
                except Exception:
                    value = ""
            rect = ctrl.BoundingRectangle
            return {"ok": True, "name": ctrl.Name, "control_type": ctrl.ControlTypeName,
                    "automation_id": ctrl.AutomationId, "class": ctrl.ClassName,
                    "value": value, "enabled": bool(ctrl.IsEnabled),
                    "offscreen": bool(ctrl.IsOffscreen),
                    "rect": {"left": rect.left, "top": rect.top,
                             "width": rect.width(), "height": rect.height()}}
        return self._run(_inner)

    def set_element_text(self, window_title: str, value: str, name: str = "",
                         control_type: str = "Edit", automation_id: str = "") -> Dict[str, Any]:
        """Interaction STRUCTURÉE : écrit via UI Automation ValuePattern (pas de clic aveugle)."""
        def _inner():
            auto = self._auto()
            ctrl = self._find_control(auto, window_title, name, control_type, automation_id)
            if ctrl is None:
                return {"ok": False, "error": "élément introuvable"}
            try:
                ctrl.GetValuePattern().SetValue(str(value))
            except Exception as exc:  # noqa: BLE001
                # Repli structuré : focus + SendInput Unicode.
                try:
                    ctrl.SetFocus()
                    time.sleep(0.1)
                except Exception:
                    pass
                return {"ok": False,
                        "error": f"ValuePattern indisponible : {exc}",
                        "fallback_suggested": "desktop_type après focus"}
            # Vérification : relire la valeur réellement stockée.
            try:
                readback = ctrl.GetValuePattern().Value or ""
            except Exception:
                readback = ""
            verified = str(value) in str(readback) or readback == str(value)
            events.record("DESKTOP_INPUT", status="ok",
                          detail=f"set_value {name or control_type} verified={verified}")
            return {"ok": True, "action": "set_element_text", "verified": verified,
                    "value_readback": readback, "expected_length": len(str(value))}
        return self._run(_inner)

    def observe(self, mission_id: str = "", label: str = "observation",
                screenshot: bool = True) -> Dict[str, Any]:
        """Observation indépendante après action : fenêtre active, fenêtres, capture."""
        def _inner():
            auto = self._auto()
            payload: Dict[str, Any] = {"ok": True, "label": label, "ts": time.time()}
            try:
                fg = auto.GetForegroundControl()
                rect = fg.BoundingRectangle
                payload["active_window"] = {"title": fg.Name, "class": fg.ClassName,
                                            "process_id": fg.ProcessId,
                                            "handle": fg.NativeWindowHandle,
                                            "rect": {"left": rect.left, "top": rect.top,
                                                     "width": rect.width(),
                                                     "height": rect.height()}}
            except Exception as exc:  # noqa: BLE001
                payload["active_window_error"] = str(exc)[:200]
            try:
                payload["windows"] = self._list_windows_inner(auto)
                payload["window_count"] = len(payload["windows"])
            except Exception as exc:  # noqa: BLE001
                payload["windows_error"] = str(exc)[:200]
            if screenshot:
                try:
                    from PIL import ImageGrab
                    folder = SCREENSHOT_DIR / (mission_id or "session")
                    folder.mkdir(parents=True, exist_ok=True)
                    target = folder / f"obs_{int(time.time() * 1000)}.png"
                    image = ImageGrab.grab(all_screens=True)
                    image.save(str(target))
                    payload["screenshot"] = str(target)
                    payload["screenshot_size"] = [image.width, image.height]
                except Exception as exc:  # noqa: BLE001
                    payload["screenshot_error"] = str(exc)[:200]
            events.record("DESKTOP_OBSERVED", mission_id=mission_id, status="ok",
                          detail=label)
            return payload
        return self._run(_inner)


engine = DesktopEngine()
