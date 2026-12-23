"""Scanned-page editing: OCR-guided raster surgery with scan-matched re-rendering.

A scanned page is handled at the pixel level, never by rebuilding the PDF:

* the page's dominant image is decoded in place and written back (no
  resampling of untouched areas), falling back to a render/flatten path for
  pages without a full-page image;
* every mode (Replace / Erase / Inpaint / Clone / Paste / Whiteout) operates
  through :mod:`pdfsurgeon.core.imaging`;
* Replace renders the new text through ``insert_htmlbox`` (HarfBuzz, so Arabic
  shapes correctly), then ages it into the scan with measured blur, grain,
  skew, ink colour and optional JPEG artefacts;
* the invisible OCR text layer is kept in sync: stale words inside the edited
  box are redacted, the replacement word is written back as render-mode-3 text
  so the document stays searchable.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Sequence

import cv2
import numpy as np
import pymupdf

from . import imaging
from .fonts import FontRegistry, has_arabic
from .ocr import (
    OCREngine,
    OCRResult,
    Word,
    ensure_tessdata_env,
    get_engine,
    inject_text_layer,
    words_in_box,
)
from .text_edit import (
    REDACT_IMAGE_NONE,
    REDACT_LINE_ART_NONE,
    REDACT_TEXT_REMOVE,
    TextStyle,
    build_html,
    clean_font_name,
)

logger = logging.getLogger(__name__)

MODES = ("replace", "erase", "inpaint", "clone", "paste", "whiteout")


# --------------------------------------------------------------- request/result

@dataclass
class ScanEditRequest:
    mode: str = "replace"
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # page points
    text: str = ""
    blend: bool = True
    dpi: int = 300
    ink_color: tuple[int, int, int] | None = None   # BGR-free: (r, g, b)
    font_size: float | None = None                  # px at raster resolution
    clone_offset: tuple[float, float] = (0.0, -40.0)
    patch: bytes | None = None                      # PNG/JPEG bytes for paste
    langs: str = "ara+fra"
    engine: str | None = None
    refresh_text_layer: bool = True
    jpeg_quality: int = 0                           # 0 = no JPEG simulation
    erase_method: str = "auto"                      # auto | flat | telea | ns
    fill_color: tuple[int, int, int] | None = None  # whiteout colour (r,g,b)
    pad_ratio: float = 0.12


@dataclass
class ScanEditResult:
    mode: str
    box_page: tuple[float, float, float, float]
    box_pixel: tuple[int, int, int, int]
    words_replaced: list[str] = field(default_factory=list)
    layer_words_added: int = 0
    layer_words_removed: int = 0
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------------- raster

@dataclass
class PageRaster:
    """The pixels of a page plus the mapping to page coordinates."""

    image: np.ndarray
    dpi: float
    kind: str                      # "image" (in place) | "render" (flattened)
    xref: int | None = None
    rect: tuple[float, float, float, float] | None = None  # placement (page pts)
    ext: str = "png"
    colorspace: int = 3
    has_smask: bool = False
    rot_fwd: object = None          # pymupdf.Matrix unrotated -> visual
    rot_inv: object = None          # pymupdf.Matrix visual -> unrotated
    rotation: int = 0

    # ---------------------------------------------------------- coordinates

    def to_pixel(self, x: float, y: float) -> tuple[float, float]:
        if self.kind == "image" and self.rect is not None:
            rx0, ry0, rx1, ry1 = self.rect
            u = (x - rx0) / max(1e-6, rx1 - rx0)
            v = (y - ry0) / max(1e-6, ry1 - ry0)
            return (u * self.image.shape[1], v * self.image.shape[0])
        # render path: page point -> visual point -> pixel
        if self.rot_fwd is not None:
            p = pymupdf.Point(x, y) * self.rot_fwd
            x, y = p.x, p.y
        s = self.dpi / 72.0
        return (x * s, y * s)

    def to_page(self, ix: float, iy: float) -> tuple[float, float]:
        if self.kind == "image" and self.rect is not None:
            rx0, ry0, rx1, ry1 = self.rect
            u = ix / max(1, self.image.shape[1])
            v = iy / max(1, self.image.shape[0])
            return (rx0 + u * (rx1 - rx0), ry0 + v * (ry1 - ry0))
        s = 72.0 / self.dpi
        x, y = ix * s, iy * s
        if self.rot_inv is not None:
            p = pymupdf.Point(x, y) * self.rot_inv
            x, y = p.x, p.y
        return (x, y)

    def box_to_pixel(self, box: Sequence[float]) -> tuple[int, int, int, int]:
        x0, y0 = self.to_pixel(box[0], box[1])
        x1, y1 = self.to_pixel(box[2], box[3])
        ix0, iy0 = int(round(min(x0, x1))), int(round(min(y0, y1)))
        ix1, iy1 = int(round(max(x0, x1))), int(round(max(y0, y1)))
        h, w = self.image.shape[:2]
        return (max(0, ix0), max(0, iy0), min(w, ix1), min(h, iy1))

    def box_to_page(self, box: Sequence[float]) -> tuple[float, float, float, float]:
        x0, y0 = self.to_page(box[0], box[1])
        x1, y1 = self.to_page(box[2], box[3])
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    # ------------------------------------------------------------- write back

    def write_back(self, doc, page) -> list[str]:
        """Persist the edited pixels.  Returns warnings."""
        warnings: list[str] = []
        if self.kind == "image" and self.xref:
            warnings.extend(self._write_image(doc))
        else:
            warnings.extend(self._flatten(doc, page))
        return warnings

    def _encode(self) -> tuple[bytes, str, str]:
        """Return (bytes, filter, ext) honouring the original encoding."""
        img = self.image
        if self.colorspace == 1:  # grayscale original
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
            if self.ext in ("jpg", "jpeg"):
                ok, buf = cv2.imencode(".jpg", gray, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                return (buf.tobytes(), "/DCTDecode", "jpg") if ok else self._png(gray)
            return self._png(gray)
        if self.ext in ("jpg", "jpeg"):
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if ok:
                return (buf.tobytes(), "/DCTDecode", "jpg")
        return self._png(img)

    @staticmethod
    def _png(img: np.ndarray) -> tuple[bytes, str, str]:
        ok, buf = cv2.imencode(".png", img)
        if not ok:  # pragma: no cover - defensive
            raise RuntimeError("PNG encoding failed")
        return (buf.tobytes(), "/FlateDecode", "png")

    def _write_image(self, doc) -> list[str]:
        warnings: list[str] = []
        data, filt, ext = self._encode()
        doc.update_stream(int(self.xref), data)
        doc.xref_set_key(int(self.xref), "Filter", filt)
        if self.colorspace == 3:
            doc.xref_set_key(int(self.xref), "ColorSpace", "/DeviceRGB")
        elif self.colorspace == 1:
            doc.xref_set_key(int(self.xref), "ColorSpace", "/DeviceGray")
        if self.has_smask:
            doc.xref_set_key(int(self.xref), "SMask", "null")
            warnings.append("The image's alpha mask was dropped after editing.")
        return warnings

    def _flatten(self, doc, page) -> list[str]:
        """Pages without a dominant image: wipe content and stamp the render."""
        warnings = ["Page content was flattened to a single image for this edit."]
        unrot = self._unrotated_rect(page)
        page.add_redact_annot(pymupdf.Rect(*unrot), fill=(1, 1, 1), cross_out=False)
        page.apply_redactions(images=1, graphics=2, text=0)
        out = self.image
        rot = int(self.rotation) % 360
        if rot == 90:
            out = cv2.rotate(out, cv2.ROTATE_90_COUNTERCLOCKWISE)
        elif rot == 180:
            out = cv2.rotate(out, cv2.ROTATE_180)
        elif rot == 270:
            out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
        data, _filt, _ext = self._png(out)
        page.insert_image(pymupdf.Rect(*unrot), stream=data, overlay=True)
        return warnings

    @staticmethod
    def _unrotated_rect(page) -> tuple[float, float, float, float]:
        rot = int(getattr(page, "rotation", 0)) % 360
        w, h = page.rect.width, page.rect.height
        if rot in (90, 270):
            w, h = h, w
        return (0.0, 0.0, w, h)


def load_raster(page, dpi: int = 300, coverage: float = 0.8) -> PageRaster:
    """Decode a page's pixels, preferring the in-place dominant scan image."""
    doc = page.parent
    rot = int(getattr(page, "rotation", 0)) % 360
    rot_fwd = page.rotation_matrix if rot else None
    rot_inv = page.derotation_matrix if rot else None

    best: tuple[float, int, tuple] | None = None
    try:
        for img in page.get_images(full=True):
            xref = img[0]
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            rect = max(rects, key=lambda r: r.width * r.height)
            page_area = page.rect.width * page.rect.height
            cov = (rect.width * rect.height) / max(1.0, page_area)
            if cov >= coverage and (best is None or cov > best[0]):
                best = (cov, xref, (rect.x0, rect.y0, rect.x1, rect.y1))
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("get_images failed: %s", exc)

    if best is not None:
        _cov, xref, rect = best
        try:
            info = doc.extract_image(xref)
            arr = np.frombuffer(info["image"], dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is not None:
                return PageRaster(
                    image=img, dpi=float(dpi), kind="image", xref=xref, rect=rect,
                    ext=info.get("ext", "png"),
                    colorspace=int(info.get("colorspace", 3) or 3),
                    has_smask=bool(info.get("smask")),
                    rotation=rot, rot_fwd=rot_fwd, rot_inv=rot_inv,
                )
        except Exception as exc:
            logger.warning("Dominant image decode failed (%s); rendering instead", exc)

    pix = page.get_pixmap(dpi=int(dpi), alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif pix.n == 4:
        img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
    else:
        img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    return PageRaster(
        image=np.ascontiguousarray(img), dpi=float(dpi), kind="render",
        rotation=rot, rot_fwd=rot_fwd, rot_inv=rot_inv,
    )


# ------------------------------------------------------------ text rendering

def render_text_overlay(
    text: str,
    box_px: Sequence[float],
    dpi: float,
    registry: FontRegistry,
    style: TextStyle,
    align: str | None = None,
    ink_color: tuple[int, int, int] | None = None,
) -> np.ndarray:
    """Render ``text`` into exactly ``box_px`` pixels as a BGRA layer.

    HarfBuzz does the shaping (via ``insert_htmlbox``); coverage is taken from
    the luminance of the black-on-white render and the requested ink colour is
    applied afterwards, so the layer can be aged like real scan ink.
    """
    x0, y0, x1, y1 = (int(round(v)) for v in box_px)
    w_px, h_px = max(1, x1 - x0), max(1, y1 - y0)
    w_pt, h_pt = w_px * 72.0 / dpi, h_px * 72.0 / dpi

    tmp = pymupdf.open()
    try:
        page = tmp.new_page(width=w_pt, height=h_pt)
        # Black ink in the CSS: luminance then becomes exact coverage.
        render_style = TextStyle(
            family=style.family, size=max(4.0, style.size), weight=style.weight,
            style=style.style, color=(0, 0, 0), rtl=style.rtl, mono=style.mono,
            serif=style.serif, source_font=style.source_font,
        )
        css, _missing = _css_for(registry, text, render_style)
        html = build_html(text, render_style, align)
        page.insert_htmlbox(
            pymupdf.Rect(0, 0, w_pt, h_pt), html, css=css, scale_low=0.0,
            archive=_archive(registry), overlay=True,
        )
        matrix = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    finally:
        tmp.close()

    if arr.shape[2] >= 3:
        bgr = cv2.cvtColor(arr[..., :3], cv2.COLOR_RGB2BGR)
    else:
        bgr = np.repeat(arr[..., :1], 3, axis=2)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    alpha = (255 - gray).astype(np.uint8)

    # Crop / pad to the exact box size (rendering rounds to whole pixels).
    layer = np.zeros((h_px, w_px, 4), dtype=np.uint8)
    hh = min(h_px, alpha.shape[0])
    ww = min(w_px, alpha.shape[1])
    color = ink_color or tuple(style.color) or (0, 0, 0)
    layer[:hh, :ww, 0] = int(color[2])
    layer[:hh, :ww, 1] = int(color[1])
    layer[:hh, :ww, 2] = int(color[0])
    layer[:hh, :ww, 3] = alpha[:hh, :ww]
    return layer


def _css_for(registry: FontRegistry, text: str, style: TextStyle):
    from .text_edit import build_css
    return build_css(registry, text, style)


def _archive(registry: FontRegistry):
    from .text_edit import _font_archive
    return _font_archive(registry)


# ------------------------------------------------------------------ editor

class ScanEditor:
    """Applies raster edit requests to scanned pages."""

    def __init__(self, registry: FontRegistry, engine: str | None = None) -> None:
        self.registry = registry
        self.engine_name = engine

    # ------------------------------------------------------------------- ocr

    def engine(self, name: str | None = None) -> OCREngine:
        ensure_tessdata_env()
        return get_engine(name or self.engine_name)

    def ocr_page(self, page, raster: PageRaster | None = None, *,
                 box: Sequence[float] | None = None, langs: str = "ara+fra",
                 engine: str | None = None) -> OCRResult:
        """OCR the whole page or just ``box`` (page points)."""
        raster = raster or load_raster(page, dpi=300)
        image = raster.image
        if box is not None:
            px = raster.box_to_pixel(box)
            image = image[px[1]:px[3], px[0]:px[2]]
            if image.size == 0:
                return OCRResult()
        eng = self.engine(engine)
        result = eng.recognize(image, langs=langs)
        if box is not None:
            px = raster.box_to_pixel(box)
            for w in result.words:
                w.box = (w.box[0] + px[0], w.box[1] + px[1],
                         w.box[2] + px[0], w.box[3] + px[1])
        return result

    def words_at(self, page, box: Sequence[float], raster: PageRaster | None = None,
                 langs: str = "ara+fra", engine: str | None = None) -> list[Word]:
        raster = raster or load_raster(page, dpi=300)
        res = self.ocr_page(page, raster, box=box, langs=langs, engine=engine)
        px = raster.box_to_pixel(box)
        return words_in_box(res.words, px)

    # ------------------------------------------------------------------ edit

    def edit(self, page, req: ScanEditRequest) -> ScanEditResult:
        if req.mode not in MODES:
            raise ValueError(f"Unknown scan mode {req.mode!r}; expected one of {MODES}")
        dpi = max(72, min(600, int(req.dpi or 300)))
        raster = load_raster(page, dpi=dpi)
        box_px = raster.box_to_pixel(req.box)
        result = ScanEditResult(mode=req.mode, box_page=tuple(req.box), box_pixel=box_px)
        if box_px[2] - box_px[0] < 2 or box_px[3] - box_px[1] < 2:
            raise ValueError("The selected area is too small to edit.")

        img = raster.image
        h, w = img.shape[:2]
        pad = max(3.0, req.pad_ratio * max(box_px[2] - box_px[0], box_px[3] - box_px[1]))
        big = imaging.clamp_box(
            (box_px[0] - pad, box_px[1] - pad, box_px[2] + pad, box_px[3] + pad), w, h,
        )

        if req.mode == "replace":
            img, result = self._replace(page, raster, img, box_px, big, req, result)
        elif req.mode in ("erase", "inpaint"):
            img = imaging.remove_background(img, box_px, method=req.erase_method)
        elif req.mode == "whiteout":
            color = req.fill_color
            img = imaging.whiteout(img, box_px,
                                   color=(color[2], color[1], color[0]) if color else None)
        elif req.mode == "clone":
            img = imaging.clone_stamp(img, box_px, src_offset=req.clone_offset)
        elif req.mode == "paste":
            if not req.patch:
                raise ValueError("Paste mode needs a patch image.")
            patch = imaging.decode_image(req.patch)
            img = imaging.paste_patch(img, patch, box_px)

        raster.image = img
        for warning in raster.write_back(page.parent, page):
            result.warnings.append(warning)

        if req.refresh_text_layer and req.mode in ("replace", "erase", "inpaint",
                                                   "whiteout", "clone"):
            added, removed = self._refresh_text_layer(
                page, req.box, req.text if req.mode == "replace" else "",
            )
            result.layer_words_added = added
            result.layer_words_removed = removed
        return result

    # -------------------------------------------------------------- internals

    def _replace(self, page, raster: PageRaster, img: np.ndarray,
                 box_px: tuple[int, int, int, int],
                 big: tuple[int, int, int, int],
                 req: ScanEditRequest,
                 result: ScanEditResult) -> tuple[np.ndarray, ScanEditResult]:
        text = (req.text or "").strip()
        if not text:
            # Replacing with nothing is an erase.
            return imaging.remove_background(img, box_px, method=req.erase_method), result

        # 1. Measure what was there (OCR may be unavailable: degrade, don't fail).
        local: list[Word] = []
        try:
            local = self.words_at(page, req.box, raster, langs=req.langs, engine=req.engine)
            result.words_replaced = [w.text for w in local]
        except Exception as exc:
            result.warnings.append(
                f"OCR unavailable for style measurement ({exc}); using box-based sizing."
            )

        # 2. Auto-detect ink colour, size and skew of the text being replaced.
        script = "arabic" if has_arabic(text) else "latin"
        est = imaging.estimate_text_style(img, box_px, script_hint=script)
        font_size_px = req.font_size or max(6.0, est.font_size)
        if not req.font_size and local:
            heights = [w.height for w in local if w.height > 0]
            if heights:
                med = float(np.median(heights))
                font_size_px = max(6.0, med / (1.30 if script == "arabic" else 1.00))

        ink_rgb = req.ink_color or tuple(int(v) for v in est.color[::-1])  # BGR -> RGB
        ink_bgr = (ink_rgb[2], ink_rgb[1], ink_rgb[0])

        # 3. Remove the old ink (background-matched, feathered).
        img = imaging.remove_background(img, big, method="auto")

        # 4. Render + blend the replacement.
        style = TextStyle(
            family=self._family_for(text),
            size=float(font_size_px) * 72.0 / raster.dpi,
            weight=400, style="normal", color=ink_rgb, rtl=has_arabic(text),
        )
        layer = render_text_overlay(
            text, box_px, raster.dpi, self.registry, style,
            align="right" if style.rtl else "left", ink_color=ink_rgb,
        )
        layer, _off = imaging.trim_alpha(layer)
        if layer.size == 0:
            result.warnings.append("The replacement text rendered empty.")
            return img, result

        if req.blend:
            params = imaging.measure_blend_params(img, big, skew_deg=est.skew_deg)
            params.jpeg_quality = int(req.jpeg_quality or 0)
            layer = imaging.apply_scan_match(layer, params, ink_color=ink_bgr)

        # 5. Composite, centred on the original word box.
        lh, lw = layer.shape[:2]
        cx = (box_px[0] + box_px[2]) / 2.0
        cy = (box_px[1] + box_px[3]) / 2.0
        ox = int(round(cx - lw / 2.0))
        oy = int(round(cy - lh / 2.0))
        img = imaging.composite_over(img, layer, (ox, oy))
        return img, result

    def _family_for(self, text: str) -> str | None:
        script = "arabic" if has_arabic(text) else "latin"
        try:
            match = self.registry.match(
                script=script, codepoints=[ord(c) for c in text],
            )
            return match.face.family
        except Exception:  # pragma: no cover - defensive
            return None

    def _refresh_text_layer(self, page, box_page: Sequence[float],
                            new_text: str) -> tuple[int, int]:
        """Keep the invisible OCR layer in sync with the visible pixels."""
        removed = 0
        try:
            stale = [
                w for w in page.get_text("words")
                if _boxes_overlap(w[:4], box_page, tol=2.0)
            ]
            for w in stale:
                page.add_redact_annot(pymupdf.Rect(*w[:4]), fill=None, cross_out=False)
            if stale:
                page.apply_redactions(
                    images=REDACT_IMAGE_NONE,
                    graphics=REDACT_LINE_ART_NONE,
                    text=REDACT_TEXT_REMOVE,
                )
                removed = len(stale)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("Stale word removal failed: %s", exc)

        added = 0
        text = (new_text or "").strip()
        if text:
            try:
                family = self._family_for(text)
                match = self.registry.match(
                    family=family, script="arabic" if has_arabic(text) else "latin",
                    codepoints=[ord(c) for c in text],
                )
                word = Word(text=text, box=tuple(box_page), confidence=100.0)
                added = inject_text_layer(page, [word], match.face.path, fontname="psocr")
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("Invisible layer injection failed: %s", exc)
        return added, removed


def _boxes_overlap(a: Sequence[float], b: Sequence[float], tol: float = 2.0) -> bool:
    return not (a[2] < b[0] - tol or b[2] < a[0] - tol
                or a[3] < b[1] - tol or b[3] < a[1] - tol)
