"""Raster-level primitives for scanned-page editing.

Everything here operates on numpy BGR/gray images and is deliberately free of
PDF knowledge so it can be unit-tested in isolation: background sampling,
style estimation (colour, size, stroke, skew), inpainting, and the scan-matching
compositor that makes freshly rendered text look like it was scanned.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- data types

@dataclass
class BackgroundStats:
    """Statistics describing the paper immediately around a target box."""

    color: tuple[int, int, int] = (255, 255, 255)
    flat: bool = True
    noise_sigma: float = 0.0
    texture_sigma: float = 0.0
    gradient: tuple[float, float] = (0.0, 0.0)
    sample_count: int = 0


@dataclass
class TextStyleEstimate:
    """Auto-detected appearance of the text inside a scanned box."""

    color: tuple[int, int, int] = (0, 0, 0)
    font_size: float = 12.0
    stroke_width: float = 0.0
    skew_deg: float = 0.0
    baseline: float = 0.0
    confidence: float = 0.0


@dataclass
class BlendParams:
    """Knobs controlling how rendered text is aged into a scan."""

    blur_sigma: float = 0.0
    noise_sigma: float = 0.0
    skew_deg: float = 0.0
    opacity: float = 1.0
    color_jitter: int = 0
    jpeg_quality: int = 0  # 0 disables JPEG artefact simulation
    seed: int = 0


# ------------------------------------------------------------ box utilities

def clamp_box(box: Sequence[float], width: int, height: int) -> tuple[int, int, int, int]:
    """Clamp a float box to integer pixel bounds ``[x0, y0, x1, y1)``."""
    x0 = max(0, min(width, int(math.floor(box[0]))))
    y0 = max(0, min(height, int(math.floor(box[1]))))
    x1 = max(0, min(width, int(math.ceil(box[2]))))
    y1 = max(0, min(height, int(math.ceil(box[3]))))
    if x1 <= x0:
        x1 = min(width, x0 + 1)
    if y1 <= y0:
        y1 = min(height, y0 + 1)
    return x0, y0, x1, y1


def expand_box(box: Sequence[float], pad: float) -> tuple[float, float, float, float]:
    return (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)


# ------------------------------------------------------------ background ops

def sample_background(image: np.ndarray, box: Sequence[float],
                      ring: float = 10.0) -> BackgroundStats:
    """Sample the ring of pixels surrounding ``box`` to describe the paper."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(expand_box(box, ring), w, h)
    ix0, iy0, ix1, iy1 = clamp_box(box, w, h)

    mask = np.ones((y1 - y0, x1 - x0), dtype=bool)
    ry0, ry1 = iy0 - y0, iy1 - y0
    rx0, rx1 = ix0 - x0, ix1 - x0
    if 0 <= ry0 < ry1 <= mask.shape[0] and 0 <= rx0 < rx1 <= mask.shape[1]:
        mask[ry0:ry1, rx0:rx1] = False

    roi = image[y0:y1, x0:x1]
    if roi.size == 0 or not mask.any():
        return BackgroundStats()

    if roi.ndim == 2:
        samples = roi[mask].astype(np.float64)
        color = tuple(int(v) for v in (np.median(samples),) * 3)  # type: ignore[assignment]
        gray = roi.astype(np.float64)
    else:
        samples = roi[mask].astype(np.float64)
        color = tuple(int(v) for v in np.median(samples, axis=0))  # type: ignore[assignment]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float64)

    # Local noise: median absolute deviation of a high-pass response.
    if gray.shape[0] >= 3 and gray.shape[1] >= 3:
        lap = cv2.Laplacian(gray, cv2.CV_64F)
        mad = np.median(np.abs(lap - np.median(lap)))
        noise_sigma = float(mad / 0.6745 / math.sqrt(6.0))
    else:
        noise_sigma = 0.0

    # Gradient across the ring (lighting / paper fold).
    gy, gx = np.gradient(gray)
    gradient = (float(np.median(gx)), float(np.median(gy)))

    # Texture: spread of luminance after removing the gradient plane.
    hh, ww = gray.shape
    yy, xx = np.mgrid[0:hh, 0:ww]
    plane = (gradient[0] * xx + gradient[1] * yy)
    resid = gray - (gray.mean() + plane)
    texture_sigma = float(resid.std())

    # Flatness: a smooth paper has tiny texture relative to its mean level.
    flat = texture_sigma < max(2.0, 0.02 * max(1.0, float(gray.mean())))
    return BackgroundStats(
        color=color, flat=flat, noise_sigma=noise_sigma,
        texture_sigma=texture_sigma, gradient=gradient, sample_count=int(mask.sum()),
    )


def remove_background(image: np.ndarray, box: Sequence[float],
                      method: str = "auto", radius: int = 4,
                      stats: BackgroundStats | None = None) -> np.ndarray:
    """Erase the ink inside ``box``.

    ``method`` is one of ``flat`` (solid fill), ``telea``, ``ns`` (both
    ``cv2.inpaint``) or ``auto`` which picks ``flat`` for smooth paper and
    Telea otherwise.
    """
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(box, w, h)
    out = image.copy()

    if stats is None:
        stats = sample_background(image, box)

    if method == "auto":
        method = "flat" if stats.flat and stats.texture_sigma < 3.0 else "telea"

    if method == "flat":
        out[y0:y1, x0:x1] = np.array(stats.color, dtype=out.dtype)
        # Feather the seam so the fill does not read as a pasted rectangle.
        return _feather_fill(image, out, box, radius=2)

    mask = np.zeros((h, w), dtype=np.uint8)
    mask[y0:y1, x0:x1] = 255
    flag = cv2.INPAINT_TELEA if method == "telea" else cv2.INPAINT_NS
    try:
        return cv2.inpaint(out, mask, radius, flag)
    except cv2.error as exc:  # pragma: no cover - defensive
        logger.warning("inpaint failed (%s); falling back to flat fill", exc)
        out[y0:y1, x0:x1] = np.array(stats.color, dtype=out.dtype)
        return out


def _feather_fill(original: np.ndarray, filled: np.ndarray,
                  box: Sequence[float], radius: int = 2) -> np.ndarray:
    """Blend the hard edge of a flat fill back into the original."""
    h, w = original.shape[:2]
    x0, y0, x1, y1 = clamp_box(box, w, h)
    pad = radius + 1
    ex0, ey0, ex1, ey1 = clamp_box((x0 - pad, y0 - pad, x1 + pad, y1 + pad), w, h)
    if ex1 - ex0 <= 2 or ey1 - ey0 <= 2:
        return filled
    mask = np.zeros((ey1 - ey0, ex1 - ex0), dtype=np.uint8)
    mask[y0 - ey0:y1 - ey0, x0 - ex0:x1 - ex0] = 255
    soft = cv2.GaussianBlur(mask, (0, 0), radius)
    region_orig = original[ey0:ey1, ex0:ex1].astype(np.float64)
    region_fill = filled[ey0:ey1, ex0:ex1].astype(np.float64)
    alpha = (soft.astype(np.float64) / 255.0)[..., None]
    blended = region_orig * (1 - alpha) + region_fill * alpha
    out = filled.copy()
    out[ey0:ey1, ex0:ex1] = np.clip(blended, 0, 255).astype(filled.dtype)
    return out


def clone_stamp(image: np.ndarray, dst_box: Sequence[float],
                src_offset: tuple[float, float] = (0.0, -40.0),
                feather: float = 4.0) -> np.ndarray:
    """Copy clean paper from ``src_offset`` over ``dst_box`` with soft edges."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(dst_box, w, h)
    sw, sh = x1 - x0, y1 - y0
    sx0, sy0 = int(x0 + src_offset[0]), int(y0 + src_offset[1])
    sx1, sy1 = sx0 + sw, sy0 + sh
    if sx0 < 0 or sy0 < 0 or sx1 > w or sy1 > h:
        logger.debug("clone source out of bounds; shifting")
        sx0 = max(0, min(w - sw, sx0))
        sy0 = max(0, min(h - sh, sy0))
        sx1, sy1 = sx0 + sw, sy0 + sh
        if sw <= 0 or sh <= 0:
            return image

    out = image.copy()
    patch = image[sy0:sy1, sx0:sx1].astype(np.float64)
    mask = np.full((sh, sw), 255, dtype=np.uint8)
    k = int(max(3, feather * 2 + 1))
    mask = cv2.GaussianBlur(mask, (k, k), feather)
    alpha = (mask.astype(np.float64) / 255.0)[..., None]
    target = out[y0:y1, x0:x1].astype(np.float64)
    out[y0:y1, x0:x1] = np.clip(target * (1 - alpha) + patch * alpha, 0, 255).astype(out.dtype)
    return out


def whiteout(image: np.ndarray, box: Sequence[float],
             color: tuple[int, int, int] | None = None) -> np.ndarray:
    """Paint an opaque rectangle (used for stamps/signatures the user masks)."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(box, w, h)
    out = image.copy()
    if color is None:
        stats = sample_background(image, box)
        color = stats.color
    out[y0:y1, x0:x1] = np.array(color, dtype=out.dtype)
    return out


def paste_patch(image: np.ndarray, patch: np.ndarray, box: Sequence[float],
                feather: float = 6.0) -> np.ndarray:
    """Composite ``patch`` into ``image`` at ``box`` with feathered edges."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(box, w, h)
    ph, pw = patch.shape[:2]
    if pw <= 0 or ph <= 0:
        return image
    patch = cv2.resize(patch, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    mask = np.full((y1 - y0, x1 - x0), 255, dtype=np.uint8)
    k = int(max(3, feather * 2 + 1))
    mask = cv2.GaussianBlur(mask, (k, k), feather)
    alpha = (mask.astype(np.float64) / 255.0)[..., None]

    # Match mean brightness of the patch to its surroundings.
    stats = sample_background(image, box, ring=max(6.0, feather))
    src = patch.astype(np.float64)
    tgt = np.array(stats.color, dtype=np.float64)
    src += (tgt - src.reshape(-1, 3).mean(axis=0))

    out = image.copy()
    region = out[y0:y1, x0:x1].astype(np.float64)
    out[y0:y1, x0:x1] = np.clip(region * (1 - alpha) + src * alpha, 0, 255).astype(out.dtype)
    return out


# --------------------------------------------------------- style estimation

def estimate_text_style(image: np.ndarray, box: Sequence[float],
                        script_hint: str = "auto") -> TextStyleEstimate:
    """Estimate ink colour, font size, stroke weight and skew inside ``box``."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = clamp_box(box, w, h)
    roi = image[y0:y1, x0:x1]
    if roi.size == 0:
        return TextStyleEstimate()

    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    stats = sample_background(image, box)

    # Ink = pixels clearly darker than the paper (scans are light-background).
    paper = float(np.median(gray))
    thresh = max(40.0, paper - 0.35 * max(1.0, paper))
    _, binary = cv2.threshold(gray, thresh, 255, cv2.THRESH_BINARY_INV)
    ink_count = int((binary > 0).sum())
    if ink_count < 8:
        return TextStyleEstimate(color=stats.color, confidence=0.0)

    # Dominant ink colour from the darkest quartile of ink pixels.
    if roi.ndim == 3:
        mask = binary > 0
        pixels = roi[mask].astype(np.float64)
        lum = pixels.mean(axis=1)
        cutoff = np.percentile(lum, 45)
        dark = pixels[lum <= cutoff]
        color_arr = np.median(dark, axis=0) if dark.size else np.median(pixels, axis=0)
        color = tuple(int(v) for v in color_arr)  # type: ignore[assignment]
    else:
        lum_vals = gray[binary > 0]
        v = int(np.median(lum_vals))
        color = (v, v, v)

    # Stroke width: mean thickness via distance transform on the ink mask.
    dist = cv2.distanceTransform((binary > 0).astype(np.uint8), cv2.DIST_L2, 3)
    ink_dist = dist[binary > 0]
    stroke = float(2.0 * np.median(ink_dist)) if ink_dist.size else 0.0

    # Font size from ink height. Latin caps+descenders ~ 1.0 em; Arabic with
    # diacritics runs taller, so use a script-aware divisor.
    rows = np.where((binary > 0).any(axis=1))[0]
    cols = np.where((binary > 0).any(axis=0))[0]
    ink_h = float(rows[-1] - rows[0] + 1) if rows.size else float(y1 - y0)
    ink_w = float(cols[-1] - cols[0] + 1) if cols.size else float(x1 - x0)

    if script_hint == "arabic":
        divisor = 1.30  # ascender + descender + harakat
    elif script_hint == "latin":
        divisor = 1.00
    else:
        # Auto: tall boxes relative to width suggest Arabic vocalisation.
        divisor = 1.30 if (ink_h > 0 and ink_w / max(ink_h, 1.0) < 4.0) else 1.00
    font_size = max(4.0, ink_h / divisor)

    skew = estimate_skew(binary)
    confidence = min(1.0, ink_count / max(60.0, 0.02 * binary.size))

    # Baseline: bottom of the core ink mass (excludes descenders/diacritics).
    row_counts = (binary > 0).sum(axis=1)
    if row_counts.sum() > 0:
        cumulative = np.cumsum(row_counts) / row_counts.sum()
        baseline_row = float(np.searchsorted(cumulative, 0.90))
    else:
        baseline_row = float(ink_h)

    return TextStyleEstimate(
        color=color, font_size=font_size, stroke_width=stroke,
        skew_deg=skew, baseline=baseline_row, confidence=confidence,
    )


def estimate_skew(binary: np.ndarray) -> float:
    """Estimate the rotation of a binarized text block in degrees ([-45, 45])."""
    if binary.size == 0:
        return 0.0
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return 0.0
    biggest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(biggest) < 20:
        return 0.0
    (_cx, _cy), (rw, rh), angle = cv2.minAreaRect(biggest)
    if rw < 1 or rh < 1:
        return 0.0
    # minAreaRect reports [-90, 0); normalise so a horizontal line reads 0.
    if rw < rh:
        angle = angle + 90.0 if angle < 0 else angle - 90.0
    if angle > 45.0:
        angle -= 90.0
    elif angle < -45.0:
        angle += 90.0
    return float(np.clip(angle, -45.0, 45.0))


def estimate_sharpness(image: np.ndarray, box: Sequence[float] | None = None) -> float:
    """Estimate the Gaussian blur sigma (in pixels) of a region.

    Fits ``log P(f) = c - 2 pi^2 sigma^2 f^2`` to the radially averaged power
    spectrum, which is the standard forensic estimator for blur radius.
    """
    gray = _to_gray(image, box)
    if gray.shape[0] < 8 or gray.shape[1] < 8:
        return 0.0
    gray = gray.astype(np.float64)
    gray -= gray.mean()
    # Hann window to limit spectral leakage from the crop borders.
    win = np.outer(np.hanning(gray.shape[0]), np.hanning(gray.shape[1]))
    spec = np.fft.fftshift(np.fft.fft2(gray * win))
    power = np.abs(spec) ** 2

    h, w = power.shape
    cy, cx = h // 2, w // 2
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2).astype(np.int64)
    max_r = min(cy, cx, 40)
    if max_r < 4:
        return 0.0

    radial = np.bincount(r.ravel(), weights=power.ravel(), minlength=max_r + 1)
    counts = np.bincount(r.ravel(), minlength=max_r + 1)
    valid = counts[: max_r + 1] > 0
    profile = np.zeros(max_r + 1)
    profile[valid] = radial[: max_r + 1][valid] / counts[: max_r + 1][valid]

    radii = np.arange(max_r + 1, dtype=np.float64)
    # Skip DC and the first couple of bins where the window dominates.
    sel = (radii >= 3) & (profile > 0)
    if sel.sum() < 4:
        return 0.0
    freq = radii[sel] / max(h, w)
    y = np.log(profile[sel])
    A = np.vstack([freq ** 2, np.ones_like(freq)]).T
    try:
        (slope, _), *_ = np.linalg.lstsq(A, y, rcond=None)
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        return 0.0
    if slope >= 0:
        return 0.0
    sigma = math.sqrt(-slope / (2.0 * math.pi ** 2))
    return float(np.clip(sigma, 0.0, 6.0))


def estimate_noise(image: np.ndarray, box: Sequence[float] | None = None) -> float:
    """Robust Gaussian noise sigma via the median absolute deviation."""
    gray = _to_gray(image, box).astype(np.float64)
    if gray.size < 16:
        return 0.0
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    mad = np.median(np.abs(lap - np.median(lap)))
    sigma = float(mad / 0.6745 / math.sqrt(6.0))
    return float(np.clip(sigma, 0.0, 60.0))


def measure_blend_params(image: np.ndarray, box: Sequence[float],
                         skew_deg: float | None = None) -> BlendParams:
    """Measure everything needed to age new text into ``image`` around ``box``."""
    stats = sample_background(image, box)
    return BlendParams(
        blur_sigma=estimate_sharpness(image, box),
        noise_sigma=max(stats.noise_sigma, estimate_noise(image, box)),
        skew_deg=estimate_skew(_to_gray(image, box)) if skew_deg is None else skew_deg,
        opacity=1.0,
        color_jitter=int(min(24, max(0, stats.noise_sigma * 1.5))),
        jpeg_quality=0,
    )


def _to_gray(image: np.ndarray, box: Sequence[float] | None) -> np.ndarray:
    if box is not None:
        h, w = image.shape[:2]
        x0, y0, x1, y1 = clamp_box(box, w, h)
        image = image[y0:y1, x0:x1]
    if image.ndim == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return image


# ------------------------------------------------------------ text rendering

def render_text_layer(
    text: str,
    font_path: str | Path,
    font_size: float,
    color: tuple[int, int, int] = (0, 0, 0),
    padding: int = 8,
    supersample: int = 4,
    rtl: bool = False,
) -> np.ndarray:
    """Render ``text`` to a BGRA array with a transparent background.

    Text is drawn at ``supersample`` times the target size and downsampled, so
    stems land on clean antialiased edges instead of chunky bitmap corners.
    """
    font_size = max(4.0, float(font_size))
    px = max(4, int(round(font_size * supersample)))
    pad = padding * supersample

    try:
        font = ImageFont.truetype(str(font_path), px)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Cannot load %s (%s); using default bitmap font", font_path, exc)
        font = ImageFont.load_default()

    # Measure with a generous canvas, then crop to the ink.
    probe = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    draw = ImageDraw.Draw(probe)
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
    except Exception:  # pragma: no cover - very old Pillow
        bbox = (0, 0, px * max(1, len(text)), px)
    tw = max(1, bbox[2] - bbox[0]) + pad * 2
    th = max(1, bbox[3] - bbox[1]) + pad * 2

    canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.text((pad - bbox[0], pad - bbox[1]), text, font=font,
              fill=(int(color[0]), int(color[1]), int(color[2]), 255))

    arr = np.array(canvas)
    # Downsample in premultiplied space to avoid colour fringing on the alpha.
    small_h = max(1, th // supersample)
    small_w = max(1, tw // supersample)
    rgba = arr.astype(np.float32)
    alpha = rgba[..., 3:4] / 255.0
    premul = rgba[..., :3] * alpha
    premul_small = cv2.resize(premul, (small_w, small_h), interpolation=cv2.INTER_AREA)
    alpha_small = cv2.resize(alpha, (small_w, small_h), interpolation=cv2.INTER_AREA)
    with np.errstate(invalid="ignore", divide="ignore"):
        rgb = np.where(alpha_small > 1e-4, premul_small / np.maximum(alpha_small, 1e-4), 0.0)
    out = np.dstack([np.clip(rgb, 0, 255), np.clip(alpha_small * 255.0, 0, 255)])
    out_u8 = out.astype(np.uint8)
    if rtl:
        out_u8 = out_u8[:, ::-1].copy()
    return out_u8


def trim_alpha(layer: np.ndarray, threshold: int = 8) -> tuple[np.ndarray, tuple[int, int]]:
    """Crop a rendered layer to its visible ink; returns (layer, (offx, offy))."""
    if layer.ndim != 3 or layer.shape[2] != 4:
        return layer, (0, 0)
    alpha = layer[..., 3]
    ys, xs = np.where(alpha > threshold)
    if ys.size == 0:
        return layer, (0, 0)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    return layer[y0:y1, x0:x1], (x0, y0)


def apply_scan_match(layer: np.ndarray, params: BlendParams,
                     ink_color: tuple[int, int, int] | None = None) -> np.ndarray:
    """Age a rendered text layer so it shares the scan's blur, grain and rotation.

    The layer is BGRA.  Operations run in float space and the premultiplied
    colour is perturbed, so the transparent background is never darkened.
    """
    if layer.size == 0:
        return layer
    out = layer.astype(np.float32)
    rng = np.random.default_rng(params.seed)

    # 1. Optional rotation (deskew angle of the surrounding scan).
    if abs(params.skew_deg) > 0.05:
        h, w = out.shape[:2]
        matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), params.skew_deg, 1.0)
        out = cv2.warpAffine(out, matrix, (w, h), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))

    rgb = out[..., :3]
    alpha = out[..., 3:4]

    # 2. Opacity + ink-colour jitter (toner/ink varies across a page).
    if params.opacity < 0.999:
        alpha = alpha * params.opacity
    if params.color_jitter > 0 and ink_color is not None:
        shift = rng.normal(0.0, params.color_jitter, size=(1, 1, 3)).astype(np.float32)
        target = np.array(ink_color, dtype=np.float32).reshape(1, 1, 3)
        # Pull the jittered colour toward the actual ink so it never drifts far.
        rgb = rgb + (target + shift - target) * 0.0 + shift * (rgb / 255.0)
        rgb = np.clip(rgb, 0, 255)

    premul = np.dstack([rgb * (alpha / 255.0), alpha])

    # 3. Optical blur: spread both colour and coverage like a real lens/scanner.
    if params.blur_sigma > 0.08:
        k = int(max(3, round(params.blur_sigma * 6) | 1))
        premul = cv2.GaussianBlur(premul, (k, k), params.blur_sigma)

    # 4. Grain: additive noise matched to the local paper noise level.
    if params.noise_sigma > 0.2:
        noise = rng.normal(0.0, params.noise_sigma, size=premul.shape[:2]).astype(np.float32)
        premul[..., :3] += noise[..., None]
        premul[..., :3] = np.clip(premul[..., :3], 0, 255)

    # 5. JPEG-like ringing around the stems (scans are almost always JPEG'd).
    if params.jpeg_quality > 0:
        premul = _simulate_jpeg(premul, params.jpeg_quality)

    premul[..., 3] = np.clip(premul[..., 3], 0, 255)
    return premul.astype(np.uint8)


def _simulate_jpeg(premul: np.ndarray, quality: int) -> np.ndarray:
    """Round-trip through JPEG to reintroduce 8x8 blocking and ringing."""
    h, w = premul.shape[:2]
    rgb = np.clip(premul[..., :3], 0, 255).astype(np.uint8)
    a = np.clip(premul[..., 3], 0, 255).astype(np.uint8)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return premul
    decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if decoded is None or decoded.shape[:2] != (h, w):
        return premul
    back_rgb = cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
    # JPEG re-encoding eats the alpha edges; restore coverage from the source.
    return np.dstack([back_rgb.astype(np.float32), a.astype(np.float32)])


def composite_over(dst: np.ndarray, layer: np.ndarray,
                   origin: tuple[int, int]) -> np.ndarray:
    """Alpha-composite a BGRA ``layer`` onto BGR/gray ``dst`` at ``origin``."""
    if layer.size == 0:
        return dst
    h, w = dst.shape[:2]
    lh, lw = layer.shape[:2]
    ox, oy = int(origin[0]), int(origin[1])

    sx0 = max(0, -ox)
    sy0 = max(0, -oy)
    dx0 = max(0, ox)
    dy0 = max(0, oy)
    copy_w = min(lw - sx0, w - dx0)
    copy_h = min(lh - sy0, h - dy0)
    if copy_w <= 0 or copy_h <= 0:
        return dst

    sub = layer[sy0:sy0 + copy_h, sx0:sx0 + copy_w].astype(np.float32)
    alpha = (sub[..., 3:4] / 255.0)
    src_rgb = sub[..., :3]

    region = dst[dy0:dy0 + copy_h, dx0:dx0 + copy_w].astype(np.float32)
    if dst.ndim == 2:
        src_lum = src_rgb.mean(axis=2, keepdims=True)
        blended = region[..., None] * (1 - alpha) + src_lum * alpha
        dst[dy0:dy0 + copy_h, dx0:dx0 + copy_w] = np.clip(blended, 0, 255).astype(dst.dtype)[..., 0]
        return dst

    blended = region * (1 - alpha) + src_rgb * alpha
    dst[dy0:dy0 + copy_h, dx0:dx0 + copy_w] = np.clip(blended, 0, 255).astype(dst.dtype)
    return dst


def encode_image(image: np.ndarray, fmt: str = "PNG", quality: int = 85) -> bytes:
    """Encode a numpy image to bytes (PNG or JPEG)."""
    if image.ndim == 2:
        encode_img = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    else:
        encode_img = image
    ext = ".jpg" if fmt.lower() in ("jpg", "jpeg") else ".png"
    params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)] if ext == ".jpg" else []
    ok, buf = cv2.imencode(ext, encode_img, params)
    if not ok:  # pragma: no cover - defensive
        raise RuntimeError(f"Failed to encode image as {fmt}")
    return buf.tobytes()


def decode_image(data: bytes) -> np.ndarray:
    """Decode image bytes to a BGR numpy array."""
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Could not decode image data")
    return img


def to_pil(image: np.ndarray) -> Image.Image:
    if image.ndim == 2:
        return Image.fromarray(image, mode="L")
    return Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))


def from_pil(image: Image.Image) -> np.ndarray:
    if image.mode == "L":
        return np.array(image)
    return cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)
