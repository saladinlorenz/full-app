"""Page-level operations: list, rotate, delete, reorder, insert, extract,
merge, split, crop and flatten.  Every operation mutates the open document of
a session; the session layer decides when to snapshot for undo.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import pymupdf

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------ payload

def page_list(doc) -> list[dict]:
    """Sidebar payload: one entry per page with cheap metadata."""
    out: list[dict] = []
    for i, page in enumerate(doc):
        try:
            text_len = len(page.get_text("text").strip())
        except Exception:  # pragma: no cover - defensive
            text_len = 0
        try:
            n_images = len(page.get_images(full=True))
        except Exception:  # pragma: no cover - defensive
            n_images = 0
        out.append({
            "index": i,
            "width": round(page.rect.width, 2),
            "height": round(page.rect.height, 2),
            "rotation": int(page.rotation) % 360,
            "text_len": text_len,
            "images": n_images,
            "has_text": text_len > 0,
        })
    return out


# ------------------------------------------------------------- operations

def rotate_pages(doc, pnos: Sequence[int], delta: int = 90) -> int:
    delta = int(delta) % 360
    count = 0
    for pno in pnos:
        page = doc.load_page(int(pno))
        page.set_rotation((int(page.rotation) + delta) % 360)
        count += 1
    return count


def set_rotation(doc, pnos: Sequence[int], value: int) -> int:
    count = 0
    for pno in pnos:
        page = doc.load_page(int(pno))
        page.set_rotation(int(value) % 360)
        count += 1
    return count


def delete_pages(doc, pnos: Sequence[int]) -> int:
    targets = sorted({int(p) for p in pnos}, reverse=True)
    if len(targets) >= doc.page_count:  # keep at least one page
        raise ValueError("Cannot delete every page; keep at least one.")
    for pno in targets:
        doc.delete_page(pno)
    return len(targets)


def reorder_pages(doc, order: Sequence[int]) -> None:
    """Reorder pages: ``order`` must be a permutation of all page indices."""
    n = doc.page_count
    order = [int(i) for i in order]
    if sorted(order) != list(range(n)):
        raise ValueError(f"Order must be a permutation of 0..{n - 1}")
    doc.select(order)


def move_page(doc, src: int, dst: int) -> None:
    n = doc.page_count
    if not (0 <= src < n and 0 <= dst < n):
        raise ValueError("Page index out of range")
    order = list(range(n))
    item = order.pop(src)
    order.insert(dst, item)
    doc.select(order)


def insert_blank(doc, pno: int | None = None, width: float = 595.0,
                 height: float = 842.0) -> int:
    """Insert a blank page; returns its index."""
    if pno is None:
        pno = doc.page_count
    page = doc.new_page(pno=int(pno), width=float(width), height=float(height))
    return page.number


def duplicate_page(doc, pno: int) -> int:
    """Copy a page (content is reused through a Form XObject)."""
    src = doc.load_page(int(pno))
    rotation = int(src.rotation)
    width, height = src.rect.width, src.rect.height
    new = doc.new_page(pno=int(pno) + 1, width=width, height=height)
    # PyMuPDF ne peut pas référencer une page du document en cours de
    # modification : on copie d'abord la page dans un document temporaire.
    tmp = pymupdf.open()
    try:
        tmp.insert_pdf(doc, from_page=int(pno), to_page=int(pno))
        new.show_pdf_page(new.rect, tmp, 0, keep_proportion=True)
    finally:
        tmp.close()
    new.set_rotation(rotation)
    return new.number


def extract_pages(doc, pnos: Sequence[int], dest_path: str | Path) -> Path:
    """Write the selected pages into a brand-new PDF file."""
    pnos = sorted({int(p) for p in pnos})
    if not pnos:
        raise ValueError("No pages selected")
    out = pymupdf.open()
    try:
        for pno in pnos:
            out.insert_pdf(doc, from_page=pno, to_page=pno)
        out.save(str(dest_path), garbage=3, deflate=True)
    finally:
        out.close()
    return Path(dest_path)


def merge_files(paths: Sequence[str | Path], dest_path: str | Path) -> Path:
    """Concatenate several PDFs into one."""
    if len(paths) < 2:
        raise ValueError("Merge needs at least two files")
    out = pymupdf.open()
    try:
        for p in paths:
            src = pymupdf.open(str(p))
            try:
                out.insert_pdf(src)
            finally:
                src.close()
        out.save(str(dest_path), garbage=3, deflate=True)
    finally:
        out.close()
    return Path(dest_path)


def split_document(doc, dest_dir: str | Path, *, every: int = 1,
                   prefix: str = "part") -> list[Path]:
    """Split into chunks of ``every`` pages."""
    if every < 1:
        raise ValueError("every must be >= 1")
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    n = doc.page_count
    part = 0
    for start in range(0, n, every):
        end = min(n, start + every) - 1
        part += 1
        out = pymupdf.open()
        try:
            out.insert_pdf(doc, from_page=start, to_page=end)
            path = dest / f"{prefix}_{part:03d}.pdf"
            out.save(str(path), garbage=3, deflate=True)
        finally:
            out.close()
        outputs.append(path)
    return outputs


def crop_page(doc, pno: int, rect: Sequence[float]) -> tuple[float, float, float, float]:
    """Set the crop box (page points, unrotated space)."""
    page = doc.load_page(int(pno))
    r = pymupdf.Rect(*rect)
    if r.width < 10 or r.height < 10:
        raise ValueError("Crop rectangle is too small")
    page.set_cropbox(r)
    return (r.x0, r.y0, r.x1, r.y1)


def reset_crop(doc, pno: int) -> None:
    page = doc.load_page(int(pno))
    page.set_cropbox(page.mediabox)


def flatten_page(page, dpi: int = 300) -> dict:
    """Rasterise a page into a single full-page image (nuclear option).

    Used for pages whose content cannot be edited natively (forms of vector
    art, weird constructs).  All original content is replaced by one image.
    """
    import numpy as np
    import cv2

    rot = int(getattr(page, "rotation", 0)) % 360
    pix = page.get_pixmap(dpi=int(dpi), alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 3:
        img = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    elif pix.n == 4:
        img = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    else:
        img = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)

    # Stamp into the *unrotated* page space, undoing the preview rotation.
    if rot == 90:
        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    elif rot == 180:
        img = cv2.rotate(img, cv2.ROTATE_180)
    elif rot == 270:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)

    w, h = page.rect.width, page.rect.height
    if rot in (90, 270):
        w, h = h, w
    ok, buf = cv2.imencode(".png", img)
    if not ok:  # pragma: no cover - defensive
        raise RuntimeError("PNG encoding failed")
    rect = pymupdf.Rect(0, 0, w, h)
    page.add_redact_annot(rect, fill=(1, 1, 1), cross_out=False)
    page.apply_redactions(images=1, graphics=2, text=0)
    page.insert_image(rect, stream=buf.tobytes(), overlay=True)
    return {"width": w, "height": h, "dpi": int(dpi)}


def insert_file_at(doc, path: str | Path, pno: int | None = None) -> list[int]:
    """Insert every page of another PDF at ``pno``; returns new indices."""
    src = pymupdf.open(str(path))
    try:
        if pno is None:
            pno = doc.page_count
        start = doc.page_count
        doc.insert_pdf(src, start_at=int(pno))
        return list(range(start, start + src.page_count))
    finally:
        src.close()
