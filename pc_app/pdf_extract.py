#!/usr/bin/env python3
"""Extraction locale de texte depuis des PDF, y compris des scans arabes.

Le texte natif est lu par PyMuPDF. Les pages sans couche texte sont rendues
en image puis passees a RapidOCR avec le modele arabe PP-OCRv5. Aucun
document ne quitte la machine.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

MAX_PAGES = 100
MAX_DPI = 300
DEFAULT_DPI = 200
MIN_TEXT_CHARS = 40
MODES = {"auto", "text", "ocr"}
LANGS = {"ar", "latin"}
JOB_TTL_S = 3600

APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
OCR_DIR = APP_DIR / "models" / "ocr"
AR_MODEL = OCR_DIR / "arabic_PP-OCRv5_mobile_rec.onnx"
AR_KEYS = OCR_DIR / "arabic_PP-OCRv5_mobile_rec.keys.txt"

_ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")

_OCR_LOCK = threading.Lock()
_OCR_ENGINES: dict[str, Any] = {}

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


class PdfError(ValueError):
    """Erreur lisible par l'interface."""


class PdfCancelled(Exception):
    """Extraction annulee par l'utilisateur."""


def status() -> dict[str, Any]:
    pymupdf_ok = False
    rapidocr_ok = importlib.util.find_spec("rapidocr_onnxruntime") is not None
    pymupdf_version = ""
    pymupdf_error = ""
    try:
        import pymupdf

        pymupdf_ok = True
        pymupdf_version = str(getattr(pymupdf, "__version__", ""))
    except Exception as exc:
        pymupdf_error = f"{type(exc).__name__}: {exc}"
    arabic_ready = AR_MODEL.is_file() and AR_KEYS.is_file()
    return {
        "available": bool(pymupdf_ok and rapidocr_ok),
        "pymupdf": pymupdf_ok,
        "pymupdf_version": pymupdf_version,
        "pymupdf_error": pymupdf_error,
        "rapidocr": bool(rapidocr_ok),
        "arabic_model": arabic_ready,
        "arabic_model_mb": round(AR_MODEL.stat().st_size / 1024**2, 2) if AR_MODEL.is_file() else 0,
        "langs": sorted(LANGS),
        "max_pages": MAX_PAGES,
        "max_dpi": MAX_DPI,
        "default_dpi": DEFAULT_DPI,
        "modes": sorted(MODES),
    }


def _engine(lang: str) -> Any:
    lang = "ar" if lang == "ar" else "latin"
    if lang in _OCR_ENGINES:
        return _OCR_ENGINES[lang]
    with _OCR_LOCK:
        if lang not in _OCR_ENGINES:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except (ImportError, OSError) as exc:
                raise PdfError(
                    "RapidOCR est indisponible. Installe rapidocr-onnxruntime et onnxruntime."
                ) from exc
            if lang == "ar":
                if not AR_MODEL.is_file() or not AR_KEYS.is_file():
                    raise PdfError(
                        "Le modele OCR arabe est absent de models/ocr."
                    )
                _OCR_ENGINES[lang] = RapidOCR(
                    rec_model_path=str(AR_MODEL),
                    rec_keys_path=str(AR_KEYS),
                )
            else:
                _OCR_ENGINES[lang] = RapidOCR()
    return _OCR_ENGINES[lang]


def parse_pages(spec: str, total: int) -> list[int]:
    """Retourne des index de pages 0-based depuis '1-5,8,10-'."""
    text = str(spec or "").strip()
    if not text:
        return list(range(total))
    if total <= 0:
        raise PdfError("Le PDF ne contient aucune page.")
    pages: set[int] = set()
    for chunk in text.replace(";", ",").split(","):
        part = chunk.strip()
        if not part:
            continue
        try:
            if "-" in part:
                left, right = part.split("-", 1)
                start = int(left) if left.strip() else 1
                end = int(right) if right.strip() else total
            else:
                start = end = int(part)
        except ValueError:
            raise PdfError(f"Plage de pages invalide : {part}") from None
        if start > end:
            start, end = end, start
        if start < 1 or end > total:
            raise PdfError(f"Page hors limites : {part} (le PDF a {total} pages).")
        pages.update(range(start - 1, end))
    if not pages:
        raise PdfError("Aucune page selectionnee.")
    if len(pages) > MAX_PAGES:
        raise PdfError(
            f"Selection trop grande : {len(pages)} pages. Limite actuelle : {MAX_PAGES}."
        )
    return sorted(pages)


def _fix_arabic_line(line: str) -> str:
    """RapidOCR sort les mots arabes dans l'ordre visuel (inverse)."""
    if not _ARABIC_RE.search(line):
        return line
    words = line.split()
    fixed = []
    for word in reversed(words):
        fixed.append(word[::-1] if _ARABIC_RE.search(word) else word)
    return " ".join(fixed)


def _enhance(png: bytes) -> bytes:
    """Ameliore les scans gris/ternes sans perdre lesdetails fins."""
    try:
        import cv2
        import numpy as np

        data = np.frombuffer(png, dtype=np.uint8)
        image = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
        if image is None:
            return png
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        image = clahe.apply(image)
        blur = cv2.GaussianBlur(image, (0, 0), 1.2)
        image = cv2.addWeighted(image, 1.5, blur, -0.5, 0)
        ok, encoded = cv2.imencode(".png", image)
        return encoded.tobytes() if ok else png
    except Exception:
        return png


def _ocr_page(png: bytes, lang: str, enhance: bool) -> tuple[str, float]:
    engine = _engine(lang)
    if enhance:
        png = _enhance(png)
    started = time.perf_counter()
    try:
        result, _scores = engine(
            png,
            box_thresh=0.35,
            unclip_ratio=1.7,
            text_score=0.35,
        )
    except Exception as exc:
        raise PdfError(f"Echec OCR : {exc}") from exc
    lines: list[str] = []
    for item in result or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            value = str(item[1] or "").strip()
            if value:
                lines.append(_fix_arabic_line(value) if lang == "ar" else value)
    return "\n".join(lines), (time.perf_counter() - started) * 1000


def _open_pdf(data: bytes) -> Any:
    if not data:
        raise PdfError("Fichier vide.")
    try:
        import pymupdf
    except (ImportError, OSError) as exc:
        raise PdfError(
            "PyMuPDF est indisponible. Installe pymupdf pour lire les PDF."
        ) from exc
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfError(f"PDF invalide ou illisible : {exc}") from exc
    if getattr(doc, "needs_pass", False):
        doc.close()
        raise PdfError("Ce PDF est protege par un mot de passe.")
    return doc


def extract(
    data: bytes,
    *,
    mode: str = "auto",
    dpi: int = DEFAULT_DPI,
    pages: str = "",
    name: str = "",
    lang: str = "ar",
    enhance: bool = True,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    mode = str(mode or "auto").strip().lower()
    if mode not in MODES:
        raise PdfError("Mode invalide : auto, text ou ocr.")
    lang = str(lang or "ar").strip().lower()
    if lang not in LANGS:
        raise PdfError("Langue OCR invalide : ar ou latin.")
    try:
        dpi = int(dpi)
    except (TypeError, ValueError):
        raise PdfError("Resolution OCR invalide.") from None
    if dpi < 100 or dpi > MAX_DPI:
        raise PdfError(f"Resolution OCR hors limites : {dpi} DPI (100 a {MAX_DPI}).")

    started = time.perf_counter()
    doc = _open_pdf(data)
    page_details: list[dict[str, Any]] = []
    parts: list[str] = []
    total = 0
    try:
        total = int(doc.page_count)
        indexes = parse_pages(pages, total)
        if progress:
            progress(0, len(indexes))
        for pos, index in enumerate(indexes, 1):
            if cancel is not None and cancel.is_set():
                raise PdfCancelled()
            page = doc.load_page(index)
            text = page.get_text("text").strip()
            method = "text"
            elapsed_ms = 0.0
            if mode == "ocr" or (mode == "auto" and len(text) < MIN_TEXT_CHARS):
                import pymupdf

                zoom = dpi / 72.0
                matrix = pymupdf.Matrix(zoom, zoom)
                pix = page.get_pixmap(
                    matrix=matrix,
                    colorspace=pymupdf.csRGB,
                    alpha=False,
                    annots=False,
                )
                png = pix.tobytes("png")
                text, elapsed_ms = _ocr_page(png, lang, enhance)
                method = "ocr"
            parts.append(text)
            page_details.append(
                {
                    "page": index + 1,
                    "method": method,
                    "chars": len(text),
                    "ms": round(elapsed_ms, 1),
                }
            )
            if progress:
                progress(pos, len(indexes))
    finally:
        doc.close()

    nonempty = [part for part in parts if part]
    body = "\n\n".join(nonempty)
    if len(parts) > 1:
        body = "\n\n".join(
            f"--- Page {item['page']} ---\n{parts[pos]}"
            for pos, item in enumerate(page_details)
            if parts[pos]
        )
    elapsed = (time.perf_counter() - started) * 1000
    ocr_pages = sum(1 for item in page_details if item["method"] == "ocr")
    return {
        "ok": bool(body.strip()),
        "name": name,
        "text": body,
        "chars": len(body),
        "pages_total": total,
        "pages_selected": len(page_details),
        "pages_text": len(page_details) - ocr_pages,
        "pages_ocr": ocr_pages,
        "dpi": dpi,
        "mode": mode,
        "lang": lang,
        "enhance": bool(enhance),
        "ms": round(elapsed, 1),
        "details": page_details,
    }


def _prune_jobs() -> None:
    now = time.time()
    with _JOBS_LOCK:
        expired = [
            job_id
            for job_id, job in _JOBS.items()
            if now - float(job.get("created", now)) > JOB_TTL_S
        ]
        for job_id in expired:
            _JOBS.pop(job_id, None)


def create_job(
    data: bytes,
    *,
    mode: str = "auto",
    dpi: int = DEFAULT_DPI,
    pages: str = "",
    name: str = "",
    lang: str = "ar",
    enhance: bool = True,
) -> dict[str, Any]:
    _prune_jobs()
    job_id = uuid.uuid4().hex
    cancel = threading.Event()
    job: dict[str, Any] = {
        "id": job_id,
        "status": "queued",
        "progress": 0,
        "total": 0,
        "name": name,
        "created": time.time(),
        "started": 0.0,
        "finished": 0.0,
        "text": "",
        "chars": 0,
        "pages_total": 0,
        "pages_selected": 0,
        "pages_text": 0,
        "pages_ocr": 0,
        "ms": 0,
        "error": "",
        "_cancel": cancel,
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job
    worker = threading.Thread(
        target=_run_job,
        args=(job_id, data, mode, dpi, pages, name, lang, enhance),
        daemon=True,
        name=f"pdf-ocr-{job_id[:6]}",
    )
    worker.start()
    return get_job(job_id)


def _run_job(
    job_id: str,
    data: bytes,
    mode: str,
    dpi: int,
    pages: str,
    name: str,
    lang: str,
    enhance: bool,
) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        cancel = job["_cancel"]
        job["status"] = "running"
        job["started"] = time.time()

    def update(done: int, total: int) -> None:
        with _JOBS_LOCK:
            current = _JOBS.get(job_id)
            if current is not None:
                current["progress"] = int(done)
                current["total"] = int(total)

    try:
        result = extract(
            data,
            mode=mode,
            dpi=dpi,
            pages=pages,
            name=name,
            lang=lang,
            enhance=enhance,
            progress=update,
            cancel=cancel,
        )
        with _JOBS_LOCK:
            current = _JOBS.get(job_id)
            if current is not None:
                if cancel.is_set():
                    current["status"] = "cancelled"
                    current["finished"] = time.time()
                    return
                current.update(result)
                current["status"] = "done"
                current["finished"] = time.time()
    except PdfCancelled:
        with _JOBS_LOCK:
            current = _JOBS.get(job_id)
            if current is not None:
                current["status"] = "cancelled"
                current["finished"] = time.time()
    except PdfError as exc:
        with _JOBS_LOCK:
            current = _JOBS.get(job_id)
            if current is not None:
                current["status"] = "error"
                current["error"] = str(exc)
                current["finished"] = time.time()
    except Exception as exc:
        with _JOBS_LOCK:
            current = _JOBS.get(job_id)
            if current is not None:
                current["status"] = "error"
                current["error"] = f"Erreur inattendue : {exc}"
                current["finished"] = time.time()


def get_job(job_id: str) -> dict[str, Any]:
    _prune_jobs()
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise PdfError("Tache PDF introuvable ou expiree.")
        return {key: value for key, value in job.items() if not key.startswith("_")}


def cancel_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise PdfError("Tache PDF introuvable ou expiree.")
        cancel = job.get("_cancel")
        if isinstance(cancel, threading.Event):
            cancel.set()
        if job["status"] in {"queued", "running"}:
            job["status"] = "cancelling"
        return {key: value for key, value in job.items() if not key.startswith("_")}
