# -*- coding: utf-8 -*-
"""Moteur navigateur réel (Playwright async, Chromium).

Le moteur possède sa propre boucle asyncio dans un thread dédié : le reste de
la gateway (FastAPI, outils synchrones) l'appelle via des méthodes bloquantes
bornées dans le temps. Une session = un contexte navigateur isolé, rattaché à
une mission, avec son dossier de téléchargements et ses captures.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from gateway.harness import HARNESS_DIR
from gateway.harness import events

SESSIONS_DIR = HARNESS_DIR / "browser_sessions"
STATE_DIR = HARNESS_DIR / "browser_state"
SCREENSHOT_DIR = HARNESS_DIR / "screenshots"
DOWNLOAD_ROOT = HARNESS_DIR / "downloads"

DEFAULT_VIEWPORT = {"width": 1366, "height": 768}
DEFAULT_TIMEOUT_MS = 45_000
MAX_SESSIONS = 6

STATES = ("CREATED", "ACTIVE", "IDLE", "CLOSED", "FAILED")


@dataclass
class Session:
    session_id: str
    mission_id: str
    context: Any = None
    page: Any = None
    state: str = "CREATED"
    created: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    downloads: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    pending_downloads: Dict[str, Any] = field(default_factory=dict)

    @property
    def downloads_dir(self) -> Path:
        return DOWNLOAD_ROOT / (self.mission_id or self.session_id)

    def public(self) -> Dict[str, Any]:
        url = ""
        title = ""
        if self.page is not None:
            try:
                url = self.page.url
            except Exception:
                url = ""
        return {
            "session_id": self.session_id,
            "mission_id": self.mission_id,
            "state": self.state,
            "url": url,
            "title": title,
            "created": self.created,
            "last_used": self.last_used,
            "downloads": len(self.downloads),
            "errors": self.errors[-5:],
        }


class BrowserEngine:
    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._pw = None
        self._browser = None
        self._sessions: Dict[str, Session] = {}
        self._lock = threading.RLock()
        self._started_at: Optional[float] = None

    # -- infrastructure -----------------------------------------------------

    def _ensure_loop(self) -> None:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return
            self._ready.clear()

            def _runner() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._ready.set()
                loop.run_forever()

            self._thread = threading.Thread(target=_runner, name="harness-browser",
                                            daemon=True)
            self._thread.start()
            self._ready.wait(10)

    def _call(self, coro_factory: Callable[[], Any], timeout: float = 120.0) -> Any:
        self._ensure_loop()
        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(coro_factory(), self._loop)
        return future.result(timeout=timeout)

    # -- cycle de vie du navigateur ----------------------------------------

    async def _async_start(self, headless: bool = True) -> Dict[str, Any]:
        from playwright.async_api import async_playwright
        if self._browser is not None:
            return {"ok": True, "note": "déjà démarré", **self._browser_info()}
        self._pw = await async_playwright().start()
        launch_args = ["--disable-dev-shm-usage"]
        try:
            self._browser = await self._pw.chromium.launch(headless=headless,
                                                           args=launch_args)
        except Exception:
            # Repli documenté : canal Chrome installé sur la machine.
            self._browser = await self._pw.chromium.launch(headless=headless,
                                                           channel="chrome",
                                                           args=launch_args)
        self._started_at = time.time()
        events.record("BROWSER_STARTED", status="ok",
                      detail=f"chromium {self._browser.version} headless={headless}")
        return {"ok": True, **self._browser_info()}

    def _browser_info(self) -> Dict[str, Any]:
        return {
            "running": self._browser is not None,
            "version": getattr(self._browser, "version", None) if self._browser else None,
            "headless": True,
            "started_at": self._started_at,
            "sessions": len([s for s in self._sessions.values() if s.state != "CLOSED"]),
        }

    def start(self, headless: bool = True) -> Dict[str, Any]:
        return self._call(lambda: self._async_start(headless))

    async def _async_stop(self) -> Dict[str, Any]:
        closed = 0
        for sid in list(self._sessions):
            try:
                await self._async_close_session(sid)
                closed += 1
            except Exception:
                pass
        browser = self._browser
        pw = self._pw
        self._browser = None
        self._pw = None
        try:
            if browser is not None:
                await browser.close()
        finally:
            if pw is not None:
                await pw.stop()
        self._started_at = None
        events.record("BROWSER_STOPPED", status="ok", detail=f"sessions fermées: {closed}")
        return {"ok": True, "closed_sessions": closed}

    def stop(self) -> Dict[str, Any]:
        if self._loop is None:
            return {"ok": True, "note": "navigateur non démarré"}
        return self._call(lambda: self._async_stop())

    # -- sessions -----------------------------------------------------------

    async def _async_create_session(self, mission_id: str,
                                    viewport: Optional[dict] = None) -> Dict[str, Any]:
        if self._browser is None:
            await self._async_start()
        active = [s for s in self._sessions.values() if s.state not in ("CLOSED", "FAILED")]
        if len(active) >= MAX_SESSIONS:
            raise RuntimeError(f"limite de {MAX_SESSIONS} sessions actives atteinte")
        sid = "bs_" + uuid.uuid4().hex[:12]
        vp = dict(DEFAULT_VIEWPORT)
        if isinstance(viewport, dict):
            vp.update({k: int(viewport[k]) for k in ("width", "height") if k in viewport})
        state_file = STATE_DIR / f"{(mission_id or sid)}.json"
        kwargs: Dict[str, Any] = {"viewport": vp, "accept_downloads": True,
                                  "ignore_https_errors": False}
        if state_file.is_file():
            try:
                kwargs["storage_state"] = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        context = await self._browser.new_context(**kwargs)
        page = await context.new_page()
        context.set_default_timeout(DEFAULT_TIMEOUT_MS)
        context.set_default_navigation_timeout(DEFAULT_TIMEOUT_MS)
        session = Session(session_id=sid, mission_id=str(mission_id or ""),
                          context=context, page=page, state="ACTIVE")
        session.downloads_dir.mkdir(parents=True, exist_ok=True)
        page.on("download", lambda d: self._on_download(session, d))
        self._sessions[sid] = session
        self._persist(session)
        events.record("SESSION_CREATED", mission_id=session.mission_id,
                      session_id=sid, status="ok",
                      detail=f"viewport {vp['width']}x{vp['height']}")
        return {"ok": True, **session.public()}

    def create_session(self, mission_id: str, viewport: Optional[dict] = None) -> Dict[str, Any]:
        return self._call(lambda: self._async_create_session(mission_id, viewport))

    def _on_download(self, session: Session, download: Any) -> None:
        """Enregistre puis sauvegarde le téléchargement dans le dossier mission."""
        try:
            suggested = download.suggested_filename or f"download_{int(time.time())}.bin"
        except Exception:
            suggested = f"download_{int(time.time())}.bin"
        record = {"filename": suggested, "state": "started", "ts": time.time()}
        session.downloads.append(record)
        events.record("DOWNLOAD_STARTED", mission_id=session.mission_id,
                      session_id=session.session_id, status="ok", detail=suggested)

        async def _save() -> None:
            try:
                target = session.downloads_dir / suggested
                if target.exists():
                    target = target.with_name(f"{target.stem}_{int(time.time())}{target.suffix}")
                await download.save_as(str(target))
                try:
                    failure = await download.failure()
                except Exception:
                    failure = None
                if failure:
                    record.update(state="failed", error=str(failure))
                    events.record("DOWNLOAD_FAILED", mission_id=session.mission_id,
                                  session_id=session.session_id, status="error",
                                  detail=f"{suggested}: {failure}")
                    return
                info = events.record_artifact(target, "download", session.mission_id)
                record.update(state="completed", path=str(target),
                              size=info.get("size"), sha256=info.get("sha256"))
                events.record("DOWNLOAD_COMPLETED", mission_id=session.mission_id,
                              session_id=session.session_id, status="ok",
                              detail=f"{suggested} ({info.get('size')} o)")
            except Exception as exc:  # noqa: BLE001
                record.update(state="failed", error=f"{type(exc).__name__}: {exc}")
                events.record("DOWNLOAD_FAILED", mission_id=session.mission_id,
                              session_id=session.session_id, status="error",
                              detail=f"{suggested}: {exc}")

        try:
            self._call(lambda: _save(), timeout=180)
        except Exception as exc:  # noqa: BLE001
            record.update(state="failed", error=f"{type(exc).__name__}: {exc}")

    async def _async_close_session(self, session_id: str) -> Dict[str, Any]:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"session inconnue : {session_id}")
        if session.state not in ("CLOSED", "FAILED"):
            try:
                STATE_DIR.mkdir(parents=True, exist_ok=True)
                state = await session.context.storage_state()
                (STATE_DIR / f"{(session.mission_id or session_id)}.json").write_text(
                    json.dumps(state), encoding="utf-8")
            except Exception:
                pass
            try:
                await session.context.close()
            except Exception:
                pass
        session.state = "CLOSED"
        session.page = None
        session.context = None
        self._persist(session)
        events.record("SESSION_CLOSED", mission_id=session.mission_id,
                      session_id=session_id, status="ok")
        return {"ok": True, "session_id": session_id, "state": "CLOSED"}

    def close_session(self, session_id: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_close_session(session_id))

    def list_sessions(self, mission_id: str = "") -> Dict[str, Any]:
        items = [s.public() for s in self._sessions.values()
                 if not mission_id or s.mission_id == mission_id]
        for item in items:
            s = self._sessions[item["session_id"]]
            if s.page is not None:
                try:
                    item["title"] = self._call(lambda s=s: s.page.title(), timeout=10) or ""
                except Exception:
                    item["title"] = ""
        return {"ok": True, "count": len(items), "sessions": items}

    def _get(self, session_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None or session.state in ("CLOSED", "FAILED") or session.page is None:
            raise KeyError(f"session inactive ou inconnue : {session_id}")
        return session

    def page(self, session_id: str) -> Any:
        return self._get(session_id).page

    # -- navigation ---------------------------------------------------------

    async def _async_navigate(self, session_id: str, url: str,
                              wait_until: str = "domcontentloaded") -> Dict[str, Any]:
        session = self._get(session_id)
        started = time.time()
        response = await session.page.goto(url, wait_until=wait_until,
                                           timeout=DEFAULT_TIMEOUT_MS)
        session.state = "IDLE"
        session.last_used = time.time()
        self._persist(session)
        payload = {
            "ok": True,
            "session_id": session_id,
            "url": session.page.url,
            "title": await session.page.title(),
            "status_code": response.status if response is not None else None,
            "load_ms": round((time.time() - started) * 1000),
        }
        events.record("PAGE_NAVIGATED", mission_id=session.mission_id,
                      session_id=session_id, status="ok", detail=url)
        return payload

    def navigate(self, session_id: str, url: str,
                 wait_until: str = "domcontentloaded") -> Dict[str, Any]:
        return self._call(lambda: self._async_navigate(session_id, url, wait_until))

    async def _async_history(self, session_id: str, action: str) -> Dict[str, Any]:
        session = self._get(session_id)
        page = session.page
        response = None
        if action == "back":
            response = await page.go_back(wait_until="domcontentloaded")
        elif action == "forward":
            response = await page.go_forward(wait_until="domcontentloaded")
        else:
            response = await page.reload(wait_until="domcontentloaded")
        session.last_used = time.time()
        return {"ok": True, "session_id": session_id, "action": action,
                "url": page.url, "title": await page.title(),
                "status_code": response.status if response is not None else None}

    def history(self, session_id: str, action: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_history(session_id, action))

    async def _async_info(self, session_id: str) -> Dict[str, Any]:
        session = self._get(session_id)
        return {"ok": True, "session_id": session_id, "url": session.page.url,
                "title": await session.page.title(),
                "viewport": session.page.viewport_size}

    def info(self, session_id: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_info(session_id))

    # -- observation --------------------------------------------------------

    async def _async_text(self, session_id: str, selector: str = "body",
                          limit: int = 20000) -> Dict[str, Any]:
        session = self._get(session_id)
        page = session.page
        if selector and selector != "body":
            text = await page.inner_text(selector)
        else:
            text = await page.inner_text("body")
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        truncated = len(text) > limit
        events.record("PAGE_OBSERVED", mission_id=session.mission_id,
                      session_id=session_id, status="ok",
                      detail=f"text {len(text)} chars")
        return {"ok": True, "session_id": session_id, "url": page.url,
                "selector": selector, "text": text[:limit],
                "length": len(text), "truncated": truncated}

    def text(self, session_id: str, selector: str = "body", limit: int = 20000) -> Dict[str, Any]:
        return self._call(lambda: self._async_text(session_id, selector, limit))

    async def _async_html(self, session_id: str, limit: int = 60000) -> Dict[str, Any]:
        session = self._get(session_id)
        html = await session.page.content()
        return {"ok": True, "session_id": session_id, "url": session.page.url,
                "html": html[:limit], "length": len(html), "truncated": len(html) > limit}

    def html(self, session_id: str, limit: int = 60000) -> Dict[str, Any]:
        return self._call(lambda: self._async_html(session_id, limit))

    async def _async_links(self, session_id: str, limit: int = 300) -> Dict[str, Any]:
        session = self._get(session_id)
        links = await session.page.eval_on_selector_all(
            "a[href]",
            "els => els.map(e => ({text: (e.innerText||'').trim().slice(0,120),"
            " href: e.href, title: e.title||''}))")
        return {"ok": True, "session_id": session_id, "url": session.page.url,
                "count": len(links), "links": links[:limit]}

    def links(self, session_id: str, limit: int = 300) -> Dict[str, Any]:
        return self._call(lambda: self._async_links(session_id, limit))

    async def _async_forms(self, session_id: str) -> Dict[str, Any]:
        session = self._get(session_id)
        forms = await session.page.eval_on_selector_all(
            "form",
            """els => els.map((f, i) => ({
                 index: i, action: f.action || '', method: (f.method||'get').toUpperCase(),
                 fields: Array.from(f.querySelectorAll('input,select,textarea')).map(e => ({
                   tag: e.tagName.toLowerCase(), type: e.type || '', name: e.name || '',
                   id: e.id || '', placeholder: e.placeholder || '', required: !!e.required,
                   options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => o.value) : []
                 }))
               }))""")
        return {"ok": True, "session_id": session_id, "url": session.page.url,
                "count": len(forms), "forms": forms}

    def forms(self, session_id: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_forms(session_id))

    async def _async_interactive(self, session_id: str, limit: int = 200) -> Dict[str, Any]:
        session = self._get(session_id)
        items = await session.page.eval_on_selector_all(
            "a,button,input,select,textarea,[role=button],[onclick]",
            """els => els.filter(e => {
                 const r = e.getBoundingClientRect();
                 return r.width > 0 && r.height > 0;
               }).map(e => ({
                 tag: e.tagName.toLowerCase(), type: e.type || '',
                 text: (e.innerText||e.value||e.placeholder||'').trim().slice(0,120),
                 id: e.id || '', name: e.name || '', role: e.getAttribute('role') || '',
                 x: Math.round(e.getBoundingClientRect().x),
                 y: Math.round(e.getBoundingClientRect().y)
               }))""")
        return {"ok": True, "session_id": session_id, "url": session.page.url,
                "count": len(items), "elements": items[:limit]}

    def interactive(self, session_id: str, limit: int = 200) -> Dict[str, Any]:
        return self._call(lambda: self._async_interactive(session_id, limit))

    async def _async_screenshot(self, session_id: str, full_page: bool = False,
                                name: str = "") -> Dict[str, Any]:
        session = self._get(session_id)
        folder = SCREENSHOT_DIR / (session.mission_id or session.session_id)
        folder.mkdir(parents=True, exist_ok=True)
        filename = (name or f"{session_id}_{int(time.time())}") + ".png"
        target = folder / filename
        await session.page.screenshot(path=str(target), full_page=bool(full_page))
        info = events.record_artifact(target, "screenshot", session.mission_id)
        events.record("SCREENSHOT_CAPTURED", mission_id=session.mission_id,
                      session_id=session_id, status="ok", detail=str(target))
        return {"ok": True, "session_id": session_id, "path": str(target),
                "size": info.get("size"), "sha256": info.get("sha256"),
                "url": session.page.url}

    def screenshot(self, session_id: str, full_page: bool = False,
                   name: str = "") -> Dict[str, Any]:
        return self._call(lambda: self._async_screenshot(session_id, full_page, name))

    # -- interaction --------------------------------------------------------

    async def _async_click(self, session_id: str, selector: str = "",
                           text: str = "", index: int = 0) -> Dict[str, Any]:
        session = self._get(session_id)
        page = session.page
        target = selector
        if not target and text:
            target = page.get_by_text(text, exact=False).nth(int(index)).first
        if not target:
            raise ValueError("sélecteur ou texte requis")
        if isinstance(target, str):
            await page.click(target, timeout=DEFAULT_TIMEOUT_MS)
        else:
            await target.click(timeout=DEFAULT_TIMEOUT_MS)
        session.last_used = time.time()
        events.record("ELEMENT_INTERACTED", mission_id=session.mission_id,
                      session_id=session_id, status="ok", detail=f"click {selector or text}")
        return {"ok": True, "session_id": session_id, "action": "click",
                "url": page.url, "title": await page.title()}

    def click(self, session_id: str, selector: str = "", text: str = "",
              index: int = 0) -> Dict[str, Any]:
        return self._call(lambda: self._async_click(session_id, selector, text, index))

    async def _async_fill(self, session_id: str, selector: str, value: str,
                          clear: bool = True) -> Dict[str, Any]:
        session = self._get(session_id)
        page = session.page
        if clear:
            await page.fill(selector, str(value), timeout=DEFAULT_TIMEOUT_MS)
        else:
            await page.type(selector, str(value), timeout=DEFAULT_TIMEOUT_MS)
        session.last_used = time.time()
        events.record("ELEMENT_INTERACTED", mission_id=session.mission_id,
                      session_id=session_id, status="ok", detail=f"fill {selector}")
        return {"ok": True, "session_id": session_id, "action": "fill",
                "selector": selector, "length": len(str(value))}

    def fill(self, session_id: str, selector: str, value: str, clear: bool = True) -> Dict[str, Any]:
        return self._call(lambda: self._async_fill(session_id, selector, value, clear))

    async def _async_select(self, session_id: str, selector: str, value: str) -> Dict[str, Any]:
        session = self._get(session_id)
        selected = await session.page.select_option(selector, value)
        return {"ok": True, "session_id": session_id, "selector": selector,
                "selected": selected}

    def select(self, session_id: str, selector: str, value: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_select(session_id, selector, value))

    async def _async_check(self, session_id: str, selector: str, checked: bool) -> Dict[str, Any]:
        session = self._get(session_id)
        if checked:
            await session.page.check(selector)
        else:
            await session.page.uncheck(selector)
        return {"ok": True, "session_id": session_id, "selector": selector,
                "checked": bool(checked)}

    def check(self, session_id: str, selector: str, checked: bool = True) -> Dict[str, Any]:
        return self._call(lambda: self._async_check(session_id, selector, checked))

    async def _async_press(self, session_id: str, key: str) -> Dict[str, Any]:
        session = self._get(session_id)
        await session.page.keyboard.press(key)
        return {"ok": True, "session_id": session_id, "key": key, "url": session.page.url}

    def press(self, session_id: str, key: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_press(session_id, key))

    async def _async_scroll(self, session_id: str, x: int = 0, y: int = 600,
                            selector: str = "") -> Dict[str, Any]:
        session = self._get(session_id)
        if selector:
            await session.page.locator(selector).scroll_into_view_if_needed()
            position = {"mode": "element", "selector": selector}
        else:
            await session.page.mouse.wheel(int(x), int(y))
            position = await session.page.evaluate(
                "() => ({x: window.scrollX, y: window.scrollY,"
                " height: document.body.scrollHeight})")
        return {"ok": True, "session_id": session_id, "position": position}

    def scroll(self, session_id: str, x: int = 0, y: int = 600,
               selector: str = "") -> Dict[str, Any]:
        return self._call(lambda: self._async_scroll(session_id, x, y, selector))

    async def _async_focus(self, session_id: str, selector: str) -> Dict[str, Any]:
        session = self._get(session_id)
        await session.page.focus(selector)
        return {"ok": True, "session_id": session_id, "selector": selector, "focused": True}

    def focus(self, session_id: str, selector: str) -> Dict[str, Any]:
        return self._call(lambda: self._async_focus(session_id, selector))

    # -- téléchargements ----------------------------------------------------

    async def _async_download(self, session_id: str, url: str,
                              filename: str = "") -> Dict[str, Any]:
        session = self._get(session_id)
        session.downloads_dir.mkdir(parents=True, exist_ok=True)
        async with session.page.expect_download(timeout=120_000) as dl_info:
            # Navigation directe : le clic est simulé par une requête de la page.
            await session.page.evaluate(
                "u => { const a = document.createElement('a'); a.href = u;"
                " a.download = ''; document.body.appendChild(a); a.click(); a.remove(); }",
                url)
        download = await dl_info.value
        suggested = filename or download.suggested_filename
        target = session.downloads_dir / suggested
        if target.exists():
            target = target.with_name(f"{target.stem}_{int(time.time())}{target.suffix}")
        await download.save_as(str(target))
        failure = await download.failure()
        if failure:
            raise RuntimeError(f"téléchargement échoué : {failure}")
        info = events.record_artifact(target, "download", session.mission_id)
        record = {"filename": suggested, "path": str(target), "state": "completed",
                  "size": info.get("size"), "sha256": info.get("sha256"), "ts": time.time()}
        session.downloads.append(record)
        events.record("DOWNLOAD_COMPLETED", mission_id=session.mission_id,
                      session_id=session_id, status="ok",
                      detail=f"{suggested} ({info.get('size')} o)")
        return {"ok": True, "session_id": session_id, **record}

    def download(self, session_id: str, url: str, filename: str = "") -> Dict[str, Any]:
        return self._call(lambda: self._async_download(session_id, url, filename),
                          timeout=180)

    def list_downloads(self, session_id: str = "", mission_id: str = "") -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        if session_id:
            session = self._sessions.get(session_id)
            if session is None:
                raise KeyError(f"session inconnue : {session_id}")
            items = list(session.downloads)
        else:
            for session in self._sessions.values():
                if mission_id and session.mission_id != mission_id:
                    continue
                items.extend(session.downloads)
        return {"ok": True, "count": len(items), "downloads": items,
                "directory": str(DOWNLOAD_ROOT / mission_id) if mission_id else str(DOWNLOAD_ROOT)}

    # -- persistance / récupération ----------------------------------------

    def _persist(self, session: Session) -> None:
        try:
            SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
            data = session.public()
            data["downloads"] = session.downloads
            (SESSIONS_DIR / f"{session.session_id}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def status(self) -> Dict[str, Any]:
        return {
            "running": self._browser is not None,
            "loop_alive": bool(self._loop and self._loop.is_running()),
            "browser": self._browser_info(),
            "sessions": [s.public() for s in self._sessions.values()],
            "limits": {"max_sessions": MAX_SESSIONS,
                       "navigation_timeout_ms": DEFAULT_TIMEOUT_MS},
            "dirs": {"sessions": str(SESSIONS_DIR), "downloads": str(DOWNLOAD_ROOT),
                     "screenshots": str(SCREENSHOT_DIR)},
        }

    def recover_stale(self) -> Dict[str, Any]:
        """Ferme les sessions marquées actives mais dont le navigateur est mort."""
        stale = []
        with self._lock:
            for sid, session in list(self._sessions.items()):
                if session.state in ("CLOSED", "FAILED"):
                    continue
                if self._browser is None:
                    session.state = "FAILED"
                    session.errors.append("navigateur arrêté : session marquée FAILED")
                    self._persist(session)
                    stale.append(sid)
        return {"browser_recover": {"stale_sessions": stale,
                                    "browser_running": self._browser is not None}}


engine = BrowserEngine()
