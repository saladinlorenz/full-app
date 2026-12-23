"""Size and quality optimisation: garbage collection, image downsampling,
font subsetting and object-stream packing.

Everything reports what it did so the UI can show before/after sizes.
"""
from __future__ import annotations

import io
import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
import pymupdf

logger = logging.getLogger(__name__)


@dataclass
class OptimizeReport:
    size_before: int = 0
    size_after: int = 0
    images_downsampled: int = 0
    fonts_subset: bool = False
    garbage_passes: int = 0
    pages: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def saved_bytes(self) -> int:
        return max(0, self.size_before - self.size_after)

    @property
    def saved_percent(self) -> float:
        if self.size_before <= 0:
            return 0.0
        return 100.0 * self.saved_bytes / self.size_before


# ------------------------------------------------------------- downsampling

def downsample_images(doc, *, target_dpi: int = 150, max_side: int = 2200,
                      quality: int = 80, page_indices: Sequence[int] | None = None) -> int:
    """Shrink oversized page images above ``target_dpi``.

    Images smaller than the threshold are left byte-identical so untouched
    pages render exactly as before.
    """
    count = 0
    pages = range(doc.page_count) if page_indices is None else page_indices
    seen: set[int] = set()
    for pno in pages:
        page = doc.load_page(int(pno))
        try:
            rects = {}
            for img in page.get_images(full=True):
                xref = img[0]
                if xref in seen:
                    continue
                rlist = page.get_image_rects(xref)
                if rlist:
                    rects[xref] = max(r.width * r.height for r in rlist)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("get_images failed on page %s: %s", pno, exc)
            continue

        for xref, area_pt2 in rects.items():
            seen.add(xref)
            try:
                info = doc.extract_image(xref)
            except Exception:
                continue
            w, h = info.get("width", 0), info.get("height", 0)
            if not w or not h:
                continue
            # Pixels per point actually used on the page.
            import math
            ppi = math.sqrt((w * h) / max(1.0, area_pt2)) * 72.0
            too_big = ppi > target_dpi * 1.15 or max(w, h) > max_side
            if not too_big:
                continue
            try:
                arr = np.frombuffer(info["image"], dtype=np.uint8)
                img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if img is None:
                    continue
                scale = min(1.0, max_side / max(w, h), (target_dpi * 1.15) / max(1.0, ppi))
                if scale >= 0.999:
                    continue
                nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
                resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
                if info.get("ext") in ("jpg", "jpeg"):
                    ok, buf = cv2.imencode(".jpg", resized,
                                           [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
                    filt, ext = "/DCTDecode", "jpg"
                else:
                    ok, buf = cv2.imencode(".png", resized)
                    filt, ext = "/FlateDecode", "png"
                if not ok:
                    continue
                doc.update_stream(xref, buf.tobytes())
                doc.xref_set_key(xref, "Filter", filt)
                doc.xref_set_key(xref, "Width", str(nw))
                doc.xref_set_key(xref, "Height", str(nh))
                if info.get("colorspace") == 3:
                    doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
                elif info.get("colorspace") == 1:
                    doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
                count += 1
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Downsample of xref %s failed: %s", xref, exc)
    return count


def convert_jpeg_to_jpeg_quality(doc, quality: int = 80) -> int:
    """Re-encode every DCTDecode image at ``quality`` (lossy, big savings)."""
    count = 0
    xrefs: set[int] = set()
    for page in doc:
        try:
            for img in page.get_images(full=True):
                xrefs.add(img[0])
        except Exception:  # pragma: no cover - defensive
            continue
    for xref in sorted(xrefs):
        try:
            obj = doc.xref_object(xref, compressed=True)
            if "/DCTDecode" not in obj:
                continue
            info = doc.extract_image(xref)
            arr = np.frombuffer(info["image"], dtype=np.uint8)
            raw = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if raw is None:
                continue
            ok, buf = cv2.imencode(".jpg", raw, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
            if not ok:
                continue
            doc.update_stream(xref, buf.tobytes())
            count += 1
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("Re-encode xref %s failed: %s", xref, exc)
    return count


# ------------------------------------------------------------- font handling

def subset_fonts(doc) -> bool:
    """Embed only the glyphs actually used (when PyMuPDF supports it)."""
    try:
        doc.subset_fonts()
        return True
    except Exception as exc:
        logger.info("Font subsetting unavailable: %s", exc)
        return False


# ------------------------------------------------------------------ saving

def save_optimized(doc, out_path: str | Path, *, garbage: int = 4,
                   deflate: bool = True, clean: bool = True,
                   subset: bool = True) -> OptimizeReport:
    """Save with maximum compactness and report the result."""
    report = OptimizeReport(pages=doc.page_count)
    if subset:
        report.fonts_subset = subset_fonts(doc)
    report.garbage_passes = int(garbage)
    try:
        doc.save(str(out_path), garbage=garbage, deflate=deflate, clean=clean,
                 pretty=False)
    except Exception as exc:
        logger.warning("Optimized save failed (%s); retrying without clean", exc)
        report.warnings.append(str(exc))
        doc.save(str(out_path), garbage=garbage, deflate=deflate, clean=False)
    return report


def optimize_file(path_in: str | Path, path_out: str | Path, *,
                  target_dpi: int = 150, max_side: int = 2200,
                  jpeg_quality: int = 80, subset: bool = True,
                  garbage: int = 4) -> OptimizeReport:
    """Open, downsample, re-encode and save a compact copy of a file."""
    path_in, path_out = Path(path_in), Path(path_out)
    report = OptimizeReport(size_before=path_in.stat().st_size)
    doc = pymupdf.open(str(path_in))
    try:
        report.pages = doc.page_count
        report.images_downsampled = downsample_images(
            doc, target_dpi=target_dpi, max_side=max_side, quality=jpeg_quality,
        )
        if jpeg_quality and jpeg_quality < 100:
            n = convert_jpeg_to_jpeg_quality(doc, quality=jpeg_quality)
            if n:
                report.warnings.append(f"{n} JPEG image(s) re-encoded at q{jpeg_quality}.")
        if subset:
            report.fonts_subset = subset_fonts(doc)
        doc.save(str(path_out), garbage=garbage, deflate=True, clean=True)
    finally:
        doc.close()
    report.size_after = path_out.stat().st_size
    return report


def document_stats(doc, path: str | Path | None = None) -> dict:
    """Cheap stats for the UI (page count, images, fonts, size)."""
    images: set[int] = set()
    fonts: set[str] = set()
    annots = 0
    for page in doc:
        try:
            for img in page.get_images(full=True):
                images.add(img[0])
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            for f in page.get_fonts(full=True):
                fonts.add(f[3] or f[2] or "?")
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            annots += len(list(page.annots() or []))
        except Exception:  # pragma: no cover - defensive
            pass
    size = 0
    if path:
        try:
            size = Path(path).stat().st_size
        except OSError:
            size = 0
    if not size:
        try:
            size = len(doc.tobytes(garbage=0))
        except Exception:  # pragma: no cover - defensive
            size = 0
    return {
        "pages": doc.page_count,
        "images": len(images),
        "fonts": sorted(fonts),
        "annots": annots,
        "bytes": size,
        "encrypted": bool(getattr(doc, "is_encrypted", False)),
        "metadata": _safe_metadata(doc),
    }


def _safe_metadata(doc) -> dict:
    try:
        md = doc.metadata or {}
        return {k: v for k, v in md.items() if v}
    except Exception:  # pragma: no cover - defensive
        return {}
