"""PDFSurgeon local server.

A single-process Flask app bound to 127.0.0.1 that owns one working document
per session, snapshots it for undo, runs OCR/editing in background jobs and
serves the vanilla-JS frontend from ``static/``.

Privacy rules enforced here:
  * files live only in a per-session folder under the system temp dir;
  * no outbound network calls of any kind;
  * every mutating request carries a per-session CSRF token;
  * the pristine upload is never overwritten until the user downloads.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

import pymupdf

from core import annotate
from core import forms as forms_mod
from core import ocr as ocr_mod
from core import optimize as optimize_mod
from core import pages as pages_mod
from core import security as security_mod
from core import text_edit
from core.fonts import FontRegistry
from core.scan_edit import MODES, ScanEditRequest, ScanEditor
from core.text_edit import (
    SearchOptions,
    apply_line_updates,
    extract_page_text,
    lines_payload,
    page_rect_to_visual,
    page_to_visual,
    plan_batch_replace,
    replace_line,
    replace_word,
    visual_to_page,
    word_payload,
)

logger = logging.getLogger("pdfsurgeon")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STORE_DIR = Path(tempfile.gettempdir()) / "pdfsurgeon_sessions"
MAX_UPLOAD_MB = int(os.environ.get("PS_MAX_UPLOAD_MB", "300"))
MAX_UNDO = 15
MAX_UNDO_BYTES = 300 * 1024 * 1024
DEFAULT_PREVIEW_DPI = 110

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
app.config["JSON_AS_ASCII"] = False

_registry = FontRegistry()
_registry.load()
_editor = ScanEditor(_registry)

CAPABILITIES: dict = {}
_CAP_LOCK = threading.Lock()
_CAP_TS = 0.0

EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="psjob")


# ============================================================ capabilities

def capabilities(force: bool = False) -> dict:
    """Probe optional integrations once, then cache for a minute."""
    global CAPABILITIES, _CAP_TS
    with _CAP_LOCK:
        if not force and CAPABILITIES and (time.time() - _CAP_TS) < 60:
            return CAPABILITIES
        versions = {"pymupdf": getattr(pymupdf, "__version__", "?")}
        for mod in ("PIL", "cv2", "numpy", "flask", "pikepdf", "fontTools",
                    "arabic_reshaper", "bidi", "pytesseract", "ocrmypdf"):
            try:
                m = __import__(mod)
                versions[mod] = getattr(m, "__version__",
                                        getattr(m, "VERSION", "?"))
            except Exception:
                versions[mod] = None
        ocr = ocr_mod.health()["ocr"]
        CAPABILITIES = {
            "ok": True,
            "versions": versions,
            "ocr": ocr,
            "fonts": {
                "families": _registry.families(),
                "dir": str(_registry.fonts_dir),
            },
            "limits": {"max_upload_mb": MAX_UPLOAD_MB, "max_undo": MAX_UNDO},
            "modes": list(MODES),
            "offline": True,
        }
        _CAP_TS = time.time()
        return CAPABILITIES


# ================================================================ sessions

@dataclass
class Session:
    sid: str
    name: str
    path: Path
    doc: object
    csrf: str
    created: float = field(default_factory=time.time)
    needs_password: bool = False
    password: str = ""
    text_cache: dict = field(default_factory=dict)
    ocr_cache: dict = field(default_factory=dict)
    undo: list = field(default_factory=list)
    redo: list = field(default_factory=list)
    undo_bytes: int = 0
    dirty: bool = False
    encrypted_file: Path | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def directory(self) -> Path:
        return self.path.parent

    # ------------------------------------------------------------- undo

    def snapshot(self) -> None:
        """Push the current document state onto the undo stack."""
        try:
            data = self.doc.tobytes(garbage=0)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Undo snapshot failed: %s", exc)
            return
        self.undo.append(data)
        self.undo_bytes += len(data)
        self.redo.clear()
        while len(self.undo) > MAX_UNDO or self.undo_bytes > MAX_UNDO_BYTES:
            dropped = self.undo.pop(0)
            self.undo_bytes -= len(dropped)
        self.dirty = True

    def push_redo(self) -> None:
        try:
            data = self.doc.tobytes(garbage=0)
            self.redo.append(data)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Redo snapshot failed: %s", exc)

    def _swap(self, data: bytes) -> None:
        new = pymupdf.open(stream=data, filetype="pdf")
        try:
            self.doc.close()
        except Exception:  # pragma: no cover - defensive
            pass
        self.doc = new
        self.invalidate_all()

    def undo_last(self) -> bool:
        if not self.undo:
            return False
        self.push_redo()
        self._swap(self.undo.pop())
        return True

    def redo_last(self) -> bool:
        if not self.redo:
            return False
        self.undo.append(self.doc.tobytes(garbage=0))
        self._swap(self.redo.pop())
        return True

    # ----------------------------------------------------------- caches

    def invalidate_page(self, pno: int) -> None:
        self.text_cache.pop(int(pno), None)
        self.ocr_cache.pop(int(pno), None)

    def invalidate_all(self) -> None:
        self.text_cache.clear()
        self.ocr_cache.clear()

    def page_text(self, pno: int):
        pno = int(pno)
        cached = self.text_cache.get(pno)
        if cached is None:
            cached = extract_page_text(self.doc.load_page(pno), pno)
            self.text_cache[pno] = cached
        return cached

    def work_file(self) -> Path:
        p = self.directory / "work.pdf"
        self.doc.save(str(p), garbage=3, deflate=True)
        return p


SESSIONS: dict[str, Session] = {}
_SESSIONS_LOCK = threading.RLock()


def safe_filename(name: str) -> str:
    name = Path(name or "document.pdf").name
    name = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name[:120]


def create_session(data: bytes, filename: str) -> Session:
    if not data:
        raise ValueError("Empty upload")
    if not data[:5].lstrip().startswith(b"%PDF") and not data[:4] == b"%PDF":
        # Accept anything PyMuPDF can open (some producers add junk before %PDF).
        try:
            probe = pymupdf.open(stream=data, filetype="pdf")
            probe.close()
        except Exception as exc:
            raise ValueError(f"Not a readable PDF: {exc}") from exc
    sid = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
    folder = STORE_DIR / sid
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / safe_filename(filename)
    path.write_bytes(data)
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise ValueError(f"Cannot open PDF: {exc}") from exc
    if not doc.is_pdf:
        doc.close()
        shutil.rmtree(folder, ignore_errors=True)
        raise ValueError("The file is not a PDF document")
    sess = Session(
        sid=sid, name=safe_filename(filename), path=path, doc=doc,
        csrf=secrets.token_urlsafe(24),
        needs_password=bool(doc.needs_pass),
    )
    with _SESSIONS_LOCK:
        SESSIONS[sid] = sess
    return sess


def get_session(sid: str) -> Session:
    with _SESSIONS_LOCK:
        sess = SESSIONS.get(sid)
    if sess is None:
        abort(404, description="Session not found or expired")
    return sess


def check_csrf(sess: Session) -> None:
    token = request.headers.get("X-PS-CSRF") or (request.form.get("csrf") if request.form else None)
    body = request.get_json(silent=True) or {}
    token = token or body.get("csrf")
    if not token or not secrets.compare_digest(str(token), sess.csrf):
        abort(403, description="CSRF token mismatch")


def body() -> dict:
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict()
    if not isinstance(data, dict):
        abort(400, description="JSON object body expected")
    return data


def opt_search(d: dict) -> SearchOptions:
    return SearchOptions(
        case_sensitive=bool(d.get("case_sensitive")),
        arabic_folding=bool(d.get("arabic_folding", True)),
        strip_accents=bool(d.get("strip_accents")),
        whole_word=bool(d.get("whole_word")),
        regex=bool(d.get("regex")),
        limit=int(d.get("limit") or 5000),
    )


def preview_to_page(page, x: float, y: float, dpi: int) -> tuple[float, float]:
    """Preview-image pixels -> unrotated page points."""
    vx, vy = x * 72.0 / dpi, y * 72.0 / dpi
    return visual_to_page(page, vx, vy)


def box_preview_to_page(page, box, dpi: int) -> tuple[float, float, float, float]:
    x0, y0 = preview_to_page(page, box[0], box[1], dpi)
    x1, y1 = preview_to_page(page, box[2], box[3], dpi)
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def report_edits(report) -> dict:
    return {
        "edits": [
            {
                "inserted": e.inserted,
                "deleted": e.deleted,
                "restored": e.restored,
                "scale": round(e.scale, 3),
                "missing_glyphs": e.missing_glyphs,
                "warnings": e.warnings,
            }
            for e in report.edits
        ],
        "restored_runs": report.restored_runs,
        "warnings": report.warnings,
    }


# ================================================================== jobs

@dataclass
class Job:
    jid: str
    kind: str
    status: str = "queued"      # queued | running | done | error
    progress: float = 0.0
    message: str = ""
    result: dict = field(default_factory=dict)
    error: str = ""
    output: Path | None = None
    started: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def set(self, *, progress: float | None = None, message: str | None = None,
            status: str | None = None) -> None:
        with self.lock:
            if progress is not None:
                self.progress = max(0.0, min(1.0, float(progress)))
            if message is not None:
                self.message = message
            if status is not None:
                self.status = status

    def payload(self) -> dict:
        with self.lock:
            return {
                "id": self.jid, "kind": self.kind, "status": self.status,
                "progress": round(self.progress, 3), "message": self.message,
                "result": self.result, "error": self.error,
            }


JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.Lock()


def new_job(kind: str) -> Job:
    job = Job(jid=uuid.uuid4().hex[:16], kind=kind)
    with _JOBS_LOCK:
        JOBS[job.jid] = job
    return job


def run_job(job: Job, fn) -> None:
    def wrapper():
        job.set(status="running", progress=0.02, message="starting")
        try:
            result = fn(job)
            with job.lock:
                job.result = result or {}
                job.status = "done"
                job.progress = 1.0
                job.message = job.message or "done"
        except Exception as exc:
            logger.exception("Job %s failed", job.jid)
            with job.lock:
                job.status = "error"
                job.error = str(exc)
                job.message = f"failed: {exc}"
    EXECUTOR.submit(wrapper)


# ============================================================== errors

@app.errorhandler(HTTPException)
def http_error(exc):
    return jsonify({"ok": False, "error": exc.description or exc.name}), exc.code


@app.errorhandler(Exception)
def unexpected_error(exc):
    logger.exception("Unhandled error")
    return jsonify({"ok": False, "error": str(exc)}), 500


# =============================================================== routes

@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "capabilities": capabilities()})


@app.post("/api/upload")
def upload():
    if "file" not in request.files:
        abort(400, description="Missing 'file' part")
    f = request.files["file"]
    data = f.read()
    try:
        sess = create_session(data, f.filename or "document.pdf")
    except ValueError as exc:
        abort(400, description=str(exc))
    return jsonify({
        "ok": True,
        "session": sess.sid,
        "name": sess.name,
        "csrf": sess.csrf,
        "needs_password": sess.needs_password,
        "pages": 0 if sess.needs_password else sess.doc.page_count,
        "stats": {} if sess.needs_password else optimize_mod.document_stats(sess.doc, sess.path),
        "security": security_mod.security_info(sess.doc).__dict__,
    })


@app.post("/api/sessions/<sid>/unlock")
def unlock(sid):
    sess = get_session(sid)
    check_csrf(sess)
    pw = str(body().get("password") or "")
    with sess.lock:
        ok = security_mod.authenticate(sess.doc, pw)
        if not ok:
            return jsonify({"ok": False, "error": "Wrong password"}), 403
        sess.needs_password = False
        sess.password = pw
        sess.invalidate_all()
        return jsonify({
            "ok": True,
            "pages": sess.doc.page_count,
            "stats": optimize_mod.document_stats(sess.doc, sess.path),
            "security": security_mod.security_info(sess.doc).__dict__,
        })


@app.post("/api/sessions/<sid>/close")
def close_session(sid):
    sess = get_session(sid)
    check_csrf(sess)
    with _SESSIONS_LOCK:
        SESSIONS.pop(sid, None)
    try:
        sess.doc.close()
    except Exception:  # pragma: no cover - defensive
        pass
    shutil.rmtree(sess.directory, ignore_errors=True)
    return jsonify({"ok": True})


@app.get("/api/sessions/<sid>/info")
def session_info(sid):
    sess = get_session(sid)
    with sess.lock:
        return jsonify({
            "ok": True,
            "name": sess.name,
            "pages": sess.doc.page_count,
            "page_list": pages_mod.page_list(sess.doc),
            "stats": optimize_mod.document_stats(sess.doc, sess.path),
            "security": security_mod.security_info(sess.doc).__dict__,
            "fields": forms_mod.fields_payload(sess.doc),
            "undo_depth": len(sess.undo),
            "redo_depth": len(sess.redo),
            "needs_password": sess.needs_password,
        })


# ---------------------------------------------------------------- preview

@app.get("/api/sessions/<sid>/pages/<int:pno>/preview")
def page_preview(sid, pno):
    sess = get_session(sid)
    dpi = max(36, min(300, int(request.args.get("dpi", DEFAULT_PREVIEW_DPI))))
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        data = pix.tobytes("png")
        rotation = int(page.rotation) % 360
    resp = send_file(io.BytesIO(data), mimetype="image/png")
    resp.headers["X-PS-ROTATION"] = str(rotation)
    resp.headers["X-PS-DPI"] = str(dpi)
    return resp


@app.get("/api/sessions/<sid>/pages/<int:pno>/text")
def page_text(sid, pno):
    sess = get_session(sid)
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        pt = sess.page_text(pno)
        page = sess.doc.load_page(pno)
        payload = [
            {**ln, "bbox": [round(v, 2) for v in
                            page_rect_to_visual(page, tuple(ln["bbox"]))]}
            for ln in lines_payload(pt)
        ]
        words = [
            {"text": w.text,
             "bbox": [round(v, 2) for v in
                      page_rect_to_visual(page, tuple(w.bbox))],
             "line": li, "index": wi, "conf": None}
            for li, line in enumerate(pt.lines)
            for wi, w in enumerate(line.words)
        ]
    return jsonify({"ok": True, "lines": payload, "words": words,
                    "page": pno, "dpi": DEFAULT_PREVIEW_DPI})


@app.post("/api/sessions/<sid>/pages/<int:pno>/hit")
def page_hit(sid, pno):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    dpi = int(d.get("dpi") or DEFAULT_PREVIEW_DPI)
    x, y = float(d["x"]), float(d["y"])
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        px, py = preview_to_page(page, x, y, dpi)
        pt = sess.page_text(pno)
        hit = pt.word_at(px, py)
        if hit is None:
            li = pt.line_at(px, py)
            if li is None:
                return jsonify({"ok": True, "word": None, "line": None})
            line = pt.lines[li]
            return jsonify({
                "ok": True, "word": None,
                "line": {"index": line.index, "text": line.text, "rtl": line.rtl,
                         "bbox": [round(v, 2) for v in
                                  page_rect_to_visual(page, line.bbox)]},
            })
        li, wi = hit
        line = pt.lines[li]
        wp = word_payload(line, wi)
        wp["bbox"] = [round(v, 2) for v in page_rect_to_visual(page, tuple(wp["bbox"]))]
        return jsonify({
            "ok": True,
            "word": wp,
            "line": {"index": line.index, "text": line.text, "rtl": line.rtl,
                     "bbox": [round(v, 2) for v in
                              page_rect_to_visual(page, line.bbox)]},
        })


# ----------------------------------------------------------- native editing

@app.post("/api/sessions/<sid>/pages/<int:pno>/edit")
def page_edit(sid, pno):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    kind = d.get("kind", "word")
    dpi = int(d.get("dpi") or DEFAULT_PREVIEW_DPI)
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        pt = sess.page_text(pno)
        line_index = int(d.get("line_index", -1))
        if not (0 <= line_index < len(pt.lines)):
            abort(400, description="line_index out of range")
        new_text = str(d.get("text") if d.get("text") is not None else "")
        sess.snapshot()
        try:
            if kind == "line":
                report = replace_line(
                    page, _registry, pt, line_index, new_text,
                    align=d.get("align"),
                    remove_graphics=bool(d.get("remove_graphics")),
                )
            elif kind == "word":
                word_index = int(d.get("word_index", -1))
                line = pt.lines[line_index]
                if not (0 <= word_index < len(line.words)):
                    abort(400, description="word_index out of range")
                report = replace_word(
                    page, _registry, pt, line_index, word_index, new_text,
                    align=d.get("align"),
                    remove_graphics=bool(d.get("remove_graphics")),
                )
            else:
                abort(400, description=f"Unknown edit kind {kind!r}")
        except Exception:
            sess.undo.pop() if sess.undo else None  # do not keep a no-op snapshot
            raise
        sess.invalidate_page(pno)
        payload = report_edits(report)
        payload.update({"ok": True, "page": pno, "undo_depth": len(sess.undo)})
        return jsonify(payload)


@app.post("/api/sessions/<sid>/pages/<int:pno>/scan")
def page_scan(sid, pno):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    mode = str(d.get("mode", "replace"))
    if mode not in MODES:
        abort(400, description=f"Unknown mode {mode!r}; expected one of {MODES}")
    dpi = int(d.get("dpi") or 300)
    box = d.get("box")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        abort(400, description="box [x0,y0,x1,y1] in preview pixels is required")
    patch = None
    if d.get("patch"):
        try:
            patch = base64.b64decode(d["patch"])
        except Exception:
            abort(400, description="patch must be base64 image data")
    ink = d.get("ink_color")
    ink_color = tuple(int(v) for v in ink[:3]) if isinstance(ink, (list, tuple)) else None
    clone_offset = d.get("clone_offset") or [0, -40]
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        page_box = box_preview_to_page(page, box, dpi)
        req = ScanEditRequest(
            mode=mode,
            box=page_box,
            text=str(d.get("text") or ""),
            blend=bool(d.get("blend", True)),
            dpi=dpi,
            ink_color=ink_color,
            font_size=float(d["font_size"]) if d.get("font_size") else None,
            clone_offset=(float(clone_offset[0]), float(clone_offset[1])),
            patch=patch,
            langs=str(d.get("langs") or "ara+fra"),
            engine=d.get("engine"),
            refresh_text_layer=bool(d.get("refresh_text_layer", True)),
            jpeg_quality=int(d.get("jpeg_quality") or 0),
            erase_method=str(d.get("erase_method") or "auto"),
        )
        sess.snapshot()
        try:
            result = _editor.edit(page, req)
        except Exception:
            if sess.undo:
                sess.undo.pop()
            raise
        sess.invalidate_page(pno)
        return jsonify({
            "ok": True,
            "page": pno,
            "mode": result.mode,
            "box_page": [round(v, 2) for v in result.box_page],
            "box_pixel": list(result.box_pixel),
            "words_replaced": result.words_replaced,
            "layer_words_added": result.layer_words_added,
            "layer_words_removed": result.layer_words_removed,
            "warnings": result.warnings,
            "undo_depth": len(sess.undo),
        })


@app.post("/api/sessions/<sid>/pages/<int:pno>/ocr")
def page_ocr(sid, pno):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    dpi = int(d.get("dpi") or 300)
    langs = str(d.get("langs") or "ara+fra")
    engine = d.get("engine")
    force = bool(d.get("force"))
    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        key = (int(dpi), langs, str(engine))
        cached = sess.ocr_cache.get(pno)
        if cached is not None and cached.get("key") == key and not force:
            return jsonify({"ok": True, "cached": True, **cached["data"]})
        try:
            result = _editor.ocr_page(page, box=None, langs=langs, engine=engine,
                                      raster=_raster_for(page, dpi))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc),
                            "hint": ocr_mod.health()["ocr"]["tesseract"]["hint"]}), 503
        words = []
        for w in result.words:
            rect = page_rect_to_visual(page, w.box)
            words.append({
                "text": w.text,
                "conf": round(w.confidence, 1),
                "rect": [round(v, 2) for v in rect],
                "low": w.confidence < 60,
            })
        data = {
            "engine": result.engine, "langs": result.langs,
            "elapsed": round(result.elapsed, 2),
            "mean_confidence": round(result.mean_confidence, 1),
            "word_count": len(words), "words": words,
        }
        sess.ocr_cache[pno] = {"key": key, "data": data}
        return jsonify({"ok": True, "cached": False, **data})


def _raster_for(page, dpi: int):
    from core.scan_edit import load_raster
    return load_raster(page, dpi=dpi)


# ------------------------------------------------------------ search/replace

@app.post("/api/sessions/<sid>/find")
def find(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    query = str(d.get("query") or "")
    if not query:
        abort(400, description="query is required")
    opts = opt_search(d)
    wanted = d.get("pages")
    with sess.lock:
        if wanted in (None, "all", []):
            pnos = list(range(sess.doc.page_count))
        else:
            pnos = [int(p) for p in wanted]
        matches = []
        for pno in pnos:
            if not (0 <= pno < sess.doc.page_count):
                continue
            page = sess.doc.load_page(pno)
            pt = sess.page_text(pno)
            for m in pt.find(query, opts):
                matches.append({
                    "page": pno,
                    "line": m.line_index,
                    "text": m.text,
                    "rect": [round(v, 2) for v in page_rect_to_visual(page, m.bbox)],
                })
        return jsonify({"ok": True, "count": len(matches), "matches": matches[:2000]})


@app.post("/api/sessions/<sid>/replace")
def replace(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    query = str(d.get("query") or "")
    replacement = str(d.get("replacement") if d.get("replacement") is not None else "")
    if not query:
        abort(400, description="query is required")
    opts = opt_search(d)
    apply_now = bool(d.get("apply"))
    with sess.lock:
        pnos = list(range(sess.doc.page_count))
        page_texts = [sess.page_text(p) for p in pnos]
        updates = plan_batch_replace(page_texts, query, replacement, opts)
        preview = [
            {"page": u.page_index, "line": u.line_index, "before": u.old_text,
             "after": u.new_text, "count": u.match_count}
            for u in updates[:200]
        ]
        if not apply_now:
            return jsonify({
                "ok": True, "applied": False,
                "lines": len(updates),
                "replacements": sum(u.match_count for u in updates),
                "preview": preview,
            })
        if not updates:
            return jsonify({"ok": True, "applied": True, "lines": 0,
                            "replacements": 0, "preview": [],
                            "warnings": ["No matches found."]})
        sess.snapshot()
        by_page: dict[int, list] = {}
        for u in updates:
            by_page.setdefault(u.page_index, []).append(u)
        all_edits, all_warnings, restored = [], [], 0
        for pno, us in by_page.items():
            page = sess.doc.load_page(int(pno))
            pt = sess.page_text(int(pno))
            report = apply_line_updates(page, _registry, pt, us,
                                        remove_graphics=bool(d.get("remove_graphics")))
            payload = report_edits(report)
            all_edits.extend(payload["edits"])
            all_warnings.extend(payload["warnings"])
            restored += payload["restored_runs"]
            sess.invalidate_page(int(pno))
        return jsonify({
            "ok": True, "applied": True,
            "lines": len(updates),
            "replacements": sum(u.match_count for u in updates),
            "edits": all_edits, "warnings": all_warnings,
            "restored_runs": restored, "undo_depth": len(sess.undo),
        })


@app.post("/api/sessions/<sid>/undo")
def undo(sid):
    sess = get_session(sid)
    check_csrf(sess)
    with sess.lock:
        ok = sess.undo_last()
        return jsonify({"ok": ok, "undo_depth": len(sess.undo),
                        "redo_depth": len(sess.redo),
                        "error": None if ok else "Nothing to undo"})


@app.post("/api/sessions/<sid>/redo")
def redo(sid):
    sess = get_session(sid)
    check_csrf(sess)
    with sess.lock:
        ok = sess.redo_last()
        return jsonify({"ok": ok, "undo_depth": len(sess.undo),
                        "redo_depth": len(sess.redo),
                        "error": None if ok else "Nothing to redo"})


# ------------------------------------------------------------- page tools

@app.post("/api/sessions/<sid>/pages/action")
def pages_action(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    action = str(d.get("action") or "")
    pnos = [int(p) for p in (d.get("pnos") or [])]
    with sess.lock:
        n = sess.doc.page_count
        if not pnos and action not in ("insert_blank", "merge"):
            pnos = list(range(n))
        sess.snapshot()
        try:
            if action == "rotate":
                pages_mod.rotate_pages(sess.doc, pnos, int(d.get("delta", 90)))
            elif action == "set_rotation":
                pages_mod.set_rotation(sess.doc, pnos, int(d.get("value", 0)))
            elif action == "delete":
                pages_mod.delete_pages(sess.doc, pnos)
            elif action == "reorder":
                pages_mod.reorder_pages(sess.doc, [int(i) for i in d["order"]])
            elif action == "move":
                pages_mod.move_page(sess.doc, int(d["src"]), int(d["dst"]))
            elif action == "duplicate":
                for pno in sorted(pnos, reverse=True):
                    pages_mod.duplicate_page(sess.doc, pno)
            elif action == "insert_blank":
                pages_mod.insert_blank(
                    sess.doc,
                    int(d["index"]) if d.get("index") is not None else None,
                    float(d.get("width") or 595), float(d.get("height") or 842),
                )
            elif action == "flatten":
                dpi = int(d.get("dpi") or 300)
                for pno in pnos:
                    pages_mod.flatten_page(sess.doc.load_page(pno), dpi=dpi)
            elif action == "crop":
                pages_mod.crop_page(sess.doc, int(pnos[0]), d["rect"])
            elif action == "reset_crop":
                for pno in pnos:
                    pages_mod.reset_crop(sess.doc, pno)
            elif action == "extract":
                out = sess.directory / "extract.pdf"
                pages_mod.extract_pages(sess.doc, pnos, out)
                sess.undo.pop() if sess.undo else None
                return jsonify({"ok": True, "download": f"/api/sessions/{sid}/file/extract.pdf"})
            else:
                sess.undo.pop() if sess.undo else None
                abort(400, description=f"Unknown page action {action!r}")
        except Exception:
            if sess.undo:
                sess.undo.pop()
            raise
        sess.invalidate_all()
        return jsonify({
            "ok": True, "action": action, "pages": len(pnos),
            "page_count": sess.doc.page_count,
            "page_list": pages_mod.page_list(sess.doc),
            "undo_depth": len(sess.undo),
        })


@app.get("/api/sessions/<sid>/file/<name>")
def session_file(sid, name):
    sess = get_session(sid)
    check_csrf_get(sess)
    target = (sess.directory / Path(name).name).resolve()
    if not str(target).startswith(str(sess.directory.resolve())) or not target.exists():
        abort(404, description="File not found")
    return send_file(target, as_attachment=True, download_name=target.name)


def check_csrf_get(sess: Session) -> None:
    token = request.args.get("csrf") or request.headers.get("X-PS-CSRF")
    if not token or not secrets.compare_digest(str(token), sess.csrf):
        abort(403, description="CSRF token mismatch")


# ----------------------------------------------------------- annotations

@app.post("/api/sessions/<sid>/pages/<int:pno>/annot")
def page_annot(sid, pno):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    action = str(d.get("action") or "")
    dpi = int(d.get("dpi") or DEFAULT_PREVIEW_DPI)

    def to_page_box(box):
        with sess.lock:
            page = sess.doc.load_page(pno)
            return box_preview_to_page(page, box, dpi)

    with sess.lock:
        if not (0 <= pno < sess.doc.page_count):
            abort(404, description="No such page")
        page = sess.doc.load_page(pno)
        sess.snapshot()
        try:
            if action in ("highlight", "underline", "strikeout", "squiggly"):
                boxes = d.get("boxes") or ([d["box"]] if d.get("box") else [])
                rects = [box_preview_to_page(page, b, dpi) for b in boxes]
                color = d.get("color", "yellow")
                if action == "highlight":
                    annotate.add_highlight(page, rects, color=color,
                                           author=str(d.get("author") or ""),
                                           content=str(d.get("content") or ""))
                elif action == "underline":
                    annotate.add_underline(page, rects, color=_rgb(color),
                                           author=str(d.get("author") or ""))
                else:
                    annotate.add_strikethrough(page, rects, color=_rgb(color),
                                               author=str(d.get("author") or ""))
            elif action == "note":
                rect = to_page_box(d["box"])
                annotate.add_note(page, (rect[0], rect[1], rect[0] + 24, rect[1] + 24),
                                  str(d.get("text") or ""),
                                  author=str(d.get("author") or ""),
                                  color=str(d.get("color") or "yellow"))
            elif action == "freetext":
                annotate.add_free_text(page, to_page_box(d["box"]),
                                       str(d.get("text") or ""),
                                       fontsize=float(d.get("fontsize") or 11),
                                       color=_rgb(d.get("color", (0, 0, 0))),
                                       fill=_rgb(d.get("fill", (1, 1, 1))))
            elif action == "stamp":
                annotate.add_stamp(page, to_page_box(d["box"]),
                                   str(d.get("text") or "APPROVED"),
                                   color=_rgb(d.get("color", (0.8, 0.1, 0.1))))
            elif action == "rect":
                annotate.add_rectangle(page, to_page_box(d["box"]),
                                       color=_rgb(d.get("color", (0.9, 0.1, 0.1))),
                                       width=float(d.get("width") or 1.5),
                                       fill=_rgb(d["fill"]) if d.get("fill") else None)
            elif action == "line":
                p0 = to_page_box(d["p0"])
                p1 = to_page_box(d["p1"])
                annotate.add_line(page, (p0[0], p0[1]), (p1[0], p1[1]),
                                  color=_rgb(d.get("color", (0.9, 0.1, 0.1))),
                                  width=float(d.get("width") or 1.5),
                                  arrows=bool(d.get("arrows")))
            elif action == "image":
                raw = base64.b64decode(d["image"])
                annotate.add_image_stamp(page, to_page_box(d["box"]), raw,
                                         opacity=float(d.get("opacity") or 1.0))
            elif action == "search_highlight":
                annotate.search_highlights(page, str(d.get("query") or ""),
                                           color=str(d.get("color") or "yellow"),
                                           author=str(d.get("author") or ""))
            elif action == "delete":
                ok = annotate.delete_annot(page, int(d.get("index", -1)))
                if not ok:
                    if sess.undo:
                        sess.undo.pop()
                    abort(404, description="Annotation not found")
            elif action == "update":
                annotate.update_note(page, int(d.get("index", -1)),
                                     str(d.get("text") or ""),
                                     d.get("author"))
            else:
                if sess.undo:
                    sess.undo.pop()
                abort(400, description=f"Unknown annotation action {action!r}")
        except Exception:
            if sess.undo:
                sess.undo.pop()
            raise
        sess.invalidate_page(pno)
        return jsonify({"ok": True, "annots": [a.__dict__ for a in
                                               annotate.list_annots(page)],
                        "undo_depth": len(sess.undo)})


@app.get("/api/sessions/<sid>/pages/<int:pno>/annots")
def page_annots(sid, pno):
    sess = get_session(sid)
    with sess.lock:
        page = sess.doc.load_page(pno)
        out = []
        for a in annotate.list_annots(page):
            out.append({
                "index": a.index, "type": a.type,
                "rect": [round(v, 2) for v in page_rect_to_visual(page, a.rect)],
                "content": a.content, "author": a.author,
                "color": list(a.color) if a.color else None,
            })
        return jsonify({"ok": True, "annots": out})


def _rgb(value):
    if value is None:
        return (0, 0, 0)
    if isinstance(value, str):
        return annotate.MARKUP_COLORS.get(value.lower(), (0, 0, 0))
    vals = [float(v) for v in list(value)[:3]]
    if any(v > 1.0 for v in vals):
        vals = [v / 255.0 for v in vals]
    return (vals[0], vals[1], vals[2])


# ----------------------------------------------------------------- fields

@app.get("/api/sessions/<sid>/fields")
def fields(sid):
    sess = get_session(sid)
    with sess.lock:
        return jsonify({"ok": True, "fields": forms_mod.fields_payload(sess.doc)})


@app.post("/api/sessions/<sid>/fields")
def fill_fields(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    values = d.get("values") or {}
    if not isinstance(values, dict):
        abort(400, description="values must be an object")
    with sess.lock:
        sess.snapshot()
        applied = forms_mod.fill_fields(sess.doc, values)
        if not any(applied.values()):
            if sess.undo:
                sess.undo.pop()
        sess.invalidate_all()
        return jsonify({"ok": True, "applied": applied,
                        "undo_depth": len(sess.undo)})


# --------------------------------------------------------------- security

@app.post("/api/sessions/<sid>/security")
def security_action(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    action = str(d.get("action") or "")
    with sess.lock:
        sess.snapshot()
        try:
            if action == "encrypt":
                pw = str(d.get("password") or "")
                if not pw:
                    abort(400, description="password is required")
                tmp = sess.directory / "encrypted.pdf"
                security_mod.encrypt_doc(sess.doc, tmp, user_pw=pw,
                                         owner_pw=str(d.get("owner_pw") or "") or pw)
                # On conserve le document de travail en clair pour pouvoir
                # continuer à l'éditer ; le fichier chiffré est téléchargé.
                sess.encrypted_file = tmp
                sess.password = ""
                result = {"encrypted": True,
                          "download": f"/api/sessions/{sid}/file/encrypted.pdf"}
            elif action == "decrypt":
                pw = str(d.get("password") or sess.password or "")
                tmp = sess.directory / "decrypted.pdf"
                security_mod.decrypt_doc(sess.doc, tmp, password=pw)
                sess._swap(tmp.read_bytes())
                sess.password = ""
                tmp.unlink(missing_ok=True)
                result = {"encrypted": False}
            elif action == "sanitize":
                work = sess.work_file()
                rep = security_mod.sanitize(
                    work, work,
                    clear_metadata=bool(d.get("clear_metadata", True)),
                    remove_javascript=bool(d.get("remove_javascript", True)),
                    remove_embedded=bool(d.get("remove_embedded", True)),
                    remove_links=bool(d.get("remove_links", False)),
                    remove_form_fields=bool(d.get("remove_form_fields", False)),
                )
                sess._swap(work.read_bytes())
                work.unlink(missing_ok=True)
                result = rep.__dict__
                result["total"] = rep.total
            elif action == "metadata":
                work = sess.work_file()
                security_mod.inject_metadata(work, work, d.get("metadata") or {})
                sess._swap(work.read_bytes())
                work.unlink(missing_ok=True)
                result = {"metadata": d.get("metadata") or {}}
            else:
                if sess.undo:
                    sess.undo.pop()
                abort(400, description=f"Unknown security action {action!r}")
        except Exception:
            if sess.undo:
                sess.undo.pop()
            raise
        sess.invalidate_all()
        return jsonify({"ok": True, "action": action, "result": result,
                        "security": security_mod.security_info(sess.doc).__dict__,
                        "undo_depth": len(sess.undo)})


# -------------------------------------------------------------- optimize

@app.post("/api/sessions/<sid>/optimize")
def optimize(sid):
    sess = get_session(sid)
    check_csrf(sess)
    d = body()
    with sess.lock:
        sess.snapshot()
        try:
            report = optimize_mod.OptimizeReport()
            report.pages = sess.doc.page_count
            report.images_downsampled = optimize_mod.downsample_images(
                sess.doc,
                target_dpi=int(d.get("dpi") or 150),
                max_side=int(d.get("max_side") or 2200),
                quality=int(d.get("quality") or 80),
            )
            if int(d.get("quality") or 80) < 100:
                n = optimize_mod.convert_jpeg_to_jpeg_quality(
                    sess.doc, quality=int(d.get("quality") or 80))
                if n:
                    report.warnings.append(f"{n} JPEG image(s) re-encoded.")
            if bool(d.get("subset", True)):
                report.fonts_subset = optimize_mod.subset_fonts(sess.doc)
            report.size_after = len(sess.doc.tobytes(garbage=3, deflate=True))
        except Exception:
            if sess.undo:
                sess.undo.pop()
            raise
        sess.invalidate_all()
        return jsonify({
            "ok": True,
            "images_downsampled": report.images_downsampled,
            "fonts_subset": report.fonts_subset,
            "size_after": report.size_after,
            "warnings": report.warnings,
            "undo_depth": len(sess.undo),
        })


# ---------------------------------------------------------------- merge

@app.post("/api/sessions/<sid>/merge")
def merge_files(sid):
    sess = get_session(sid)
    check_csrf(sess)
    if "files" not in request.files:
        abort(400, description="Missing 'files' part")
    files = request.files.getlist("files")
    if not files:
        abort(400, description="No files provided")
    with sess.lock:
        sess.snapshot()
        added = 0
        for f in files:
            data = f.read()
            src = pymupdf.open(stream=data, filetype="pdf")
            try:
                if src.needs_pass and not src.authenticate(str(body().get("password") or "")):
                    abort(400, description=f"{f.filename}: password required")
                sess.doc.insert_pdf(src)
                added += src.page_count
            finally:
                src.close()
        sess.invalidate_all()
        return jsonify({"ok": True, "added": added,
                        "page_count": sess.doc.page_count,
                        "page_list": pages_mod.page_list(sess.doc),
                        "undo_depth": len(sess.undo)})


# --------------------------------------------------------------- download

@app.get("/api/sessions/<sid>/download")
def download(sid):
    sess = get_session(sid)
    check_csrf_get(sess)
    do_sanitize = request.args.get("sanitize") in ("1", "true")
    do_optimize = request.args.get("optimize") in ("1", "true")
    dpi = int(request.args.get("dpi") or 150)
    quality = int(request.args.get("quality") or 80)
    name = safe_filename(request.args.get("name") or sess.name)

    with sess.lock:
        data = sess.doc.tobytes(garbage=3, deflate=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="psdl_", dir=STORE_DIR if STORE_DIR.exists() else None))
    out = tmpdir / name
    out.write_bytes(data)
    try:
        if do_sanitize:
            security_mod.sanitize(out, out)
        if do_optimize:
            optimize_mod.optimize_file(out, out, target_dpi=dpi,
                                       jpeg_quality=quality)
        return send_file(out, as_attachment=True, download_name=name,
                         mimetype="application/pdf")
    finally:
        # The temp folder is removed shortly after the response is sent.
        threading.Timer(60.0, lambda: shutil.rmtree(tmpdir, ignore_errors=True)).start()


# ------------------------------------------------------------ batch jobs

@app.post("/api/batch/replace")
def batch_replace():
    if "files" not in request.files:
        abort(400, description="Missing 'files' part")
    files = request.files.getlist("files")
    form = request.form
    query = form.get("query") or ""
    replacement = form.get("replacement") or ""
    if not query:
        abort(400, description="query is required")
    if not files:
        abort(400, description="No files provided")

    opts = SearchOptions(
        case_sensitive=form.get("case_sensitive") == "1",
        arabic_folding=form.get("arabic_folding", "1") != "0",
        strip_accents=form.get("strip_accents") == "1",
        whole_word=form.get("whole_word") == "1",
        regex=form.get("regex") == "1",
    )
    job = new_job("batch_replace")
    inbox = STORE_DIR / f"batch_{job.jid}"
    inbox.mkdir(parents=True, exist_ok=True)
    saved = []
    for i, f in enumerate(files):
        p = inbox / safe_filename(f.filename or f"file_{i}.pdf")
        f.save(str(p))
        saved.append(p)

    def work(job: Job):
        out_dir = inbox / "out"
        out_dir.mkdir(exist_ok=True)
        results = []
        total = len(saved)
        for i, path in enumerate(saved):
            job.set(progress=0.05 + 0.9 * i / total, message=f"processing {path.name}")
            try:
                doc = pymupdf.open(str(path))
                if doc.needs_pass:
                    doc.close()
                    results.append({"file": path.name, "ok": False,
                                    "error": "password required"})
                    continue
                pnos = list(range(doc.page_count))
                page_texts = [text_edit.extract_page_text(doc.load_page(p), p)
                              for p in pnos]
                updates = plan_batch_replace(page_texts, query, replacement, opts)
                by_page: dict[int, list] = {}
                for u in updates:
                    by_page.setdefault(u.page_index, []).append(u)
                warnings = []
                for pno, us in by_page.items():
                    page = doc.load_page(int(pno))
                    pt = page_texts[int(pno)]
                    rep = apply_line_updates(page, _registry, pt, us)
                    warnings.extend(rep.warnings)
                out_path = out_dir / path.name
                if updates:
                    doc.save(str(out_path), garbage=3, deflate=True, clean=True)
                else:
                    shutil.copy2(path, out_path)
                doc.close()
                results.append({
                    "file": path.name, "ok": True,
                    "lines": len(updates),
                    "replacements": sum(u.match_count for u in updates),
                    "warnings": warnings[:10],
                    "out": out_path.name,
                })
            except Exception as exc:
                logger.exception("Batch item failed: %s", path)
                results.append({"file": path.name, "ok": False, "error": str(exc)})
        job.set(progress=0.97, message="building archive")
        zip_path = inbox / "results.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for r in results:
                if r.get("ok") and r.get("out"):
                    zf.write(out_dir / r["out"], arcname=r["out"])
            zf.writestr("report.json",
                        json.dumps(results, ensure_ascii=False, indent=2))
        job.output = zip_path
        job.set(progress=1.0, message="done")
        return {"files": results,
                "download": f"/api/batch/{job.jid}/download"}

    run_job(job, work)
    return jsonify({"ok": True, "job": job.jid})


@app.get("/api/batch/<jid>/download")
def batch_download(jid):
    with _JOBS_LOCK:
        job = JOBS.get(jid)
    if job is None or job.output is None or not job.output.exists():
        abort(404, description="Batch result not ready")
    return send_file(job.output, as_attachment=True, download_name="pdfsurgeon_results.zip")


@app.get("/api/jobs/<jid>")
def job_status(jid):
    with _JOBS_LOCK:
        job = JOBS.get(jid)
    if job is None:
        abort(404, description="Unknown job")
    return jsonify({"ok": True, **job.payload()})


# ================================================================== main

def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("PS_PORT", "5100"))
    host = os.environ.get("PS_HOST", "127.0.0.1")
    caps = capabilities(force=True)
    engines = ", ".join(e["name"] for e in caps["ocr"]["engines"]) or "none"
    t = caps["ocr"]["tesseract"]
    if caps["ocr"]["available"]:
        ocr_line = f"ready ({engines})"
    else:
        ocr_line = "NOT AVAILABLE"
    print("=" * 62)
    print("  PDFSurgeon - local, offline PDF surgery")
    print(f"  Open  http://{host}:{port}/")
    print(f"  OCR   {ocr_line}")
    if not t["found"] or not (t["has_ara"] and t["has_fra"]):
        print(f"  Hint  {t['hint']}")
    print("  No network access is ever made by this application.")
    print("=" * 62)
    app.run(host=host, port=port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
