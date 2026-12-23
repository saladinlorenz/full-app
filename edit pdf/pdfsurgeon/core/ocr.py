"""OCR engine abstraction, Arabic normalisation, and invisible text layers.

An :class:`OCREngine` turns a page image into word boxes with confidences.
Tesseract is the default backend; EasyOCR / PaddleOCR / Surya adapters are
discovered lazily at startup so a missing optional dependency never breaks the
app -- it only narrows the list of engines offered in the UI.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol, Sequence

import numpy as np

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------- records

@dataclass
class Word:
    """One OCR word.  ``box`` is ``(x0, y0, x1, y1)`` in image pixels."""

    text: str
    box: tuple[float, float, float, float]
    confidence: float
    line_id: int = 0
    block_id: int = 0
    paragraph_id: int = 0

    @property
    def center(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.box
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]


@dataclass
class OCRResult:
    """Words for one page plus how long the engine took."""

    words: list[Word] = field(default_factory=list)
    engine: str = ""
    langs: str = ""
    elapsed: float = 0.0
    mean_confidence: float = 0.0

    @property
    def low_confidence(self) -> list[Word]:
        return [w for w in self.words if w.confidence < 60.0]

    def lines(self) -> list[list[Word]]:
        """Group words into reading-order lines (RTL aware via x-ordering)."""
        buckets: dict[tuple[int, int], list[Word]] = {}
        for w in self.words:
            # Vertical tolerance: half the word height, quantised to 4 px.
            key = (w.block_id, int(round(w.box[1] / 8.0)))
            buckets.setdefault(key, []).append(w)
        out: list[list[Word]] = []
        for group in buckets.values():
            group.sort(key=lambda w: w.box[0])  # left-to-right; bidi applied later
            out.append(group)
        out.sort(key=lambda line: (min(w.box[1] for w in line), min(w.box[0] for w in line)))
        return out

    def paragraphs(self) -> list[list[Word]]:
        lines = self.lines()
        paras: list[list[Word]] = []
        for line in lines:
            if not line:
                continue
            if paras:
                prev = paras[-1][-1]
                gap = min(w.box[1] for w in line) - prev.box[3]
                prev_h = max(1.0, prev.height)
                if gap < prev_h * 1.6 and line[0].block_id == prev.block_id:
                    paras[-1].extend(line)
                    continue
            paras.append(list(line))
        return paras


class OCREngine(Protocol):
    """Minimal contract every OCR backend must satisfy."""

    name: str
    label: str

    def available(self) -> bool: ...

    def languages(self) -> list[str]: ...

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult: ...


# ------------------------------------------------------------- capabilities

def tesseract_cmd() -> str | None:
    """Locate the tesseract binary, honouring ``TESSERACT_CMD``/``tesseract``."""
    import os

    for key in ("TESSERACT_CMD", "TESSERACT_PATH"):
        val = os.environ.get(key)
        if val and Path(val).exists():
            return val
    found = shutil.which("tesseract")
    if found:
        return found
    # Common Windows install locations.
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
    ]
    for c in candidates:
        p = Path(c)
        if p.exists():
            return str(p)
    return None


def tessdata_dir() -> Path | None:
    """Locate a tessdata directory that actually contains language packs.

    The system install under ``Program Files`` is usually not writable, so
    language packs are commonly dropped in a per-user tessdata folder.  We prefer
    whichever directory holds ``ara``/``fra`` so OCR works out of the box.
    """
    import os

    candidates: list[Path] = []
    env = os.environ.get("TESSDATA_PREFIX")
    if env:
        p = Path(env)
        candidates.append(p if p.name.lower() == "tessdata" else p / "tessdata")
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates += [
        local / "Tesseract-OCR" / "tessdata",
        Path(r"C:\Program Files\Tesseract-OCR\tessdata"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tessdata"),
    ]
    for c in candidates:
        if (c / "eng.traineddata").exists() or (c / "ara.traineddata").exists():
            return c
    return None


def ensure_tessdata_env() -> str | None:
    """Point ``TESSDATA_PREFIX`` at the best tessdata dir; return it.

    Called before any OCR invocation so language packs installed outside the
    system directory are picked up without the user configuring anything.
    """
    import os

    chosen = tessdata_dir()
    if chosen is None:
        return None
    current = os.environ.get("TESSDATA_PREFIX")
    if current and Path(current) == chosen:
        return str(chosen)
    # Only override when the configured dir lacks the packs we need.
    need = {"ara", "fra"}
    have = {p.stem for p in chosen.glob("*.traineddata")}
    if not need or need & have or not current:
        os.environ["TESSDATA_PREFIX"] = str(chosen)
    return os.environ.get("TESSDATA_PREFIX")


def _run(cmd: Sequence[str], timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)


class TesseractEngine:
    """ pytesseract-backed engine using ``image_to_data`` for word boxes. """

    name = "tesseract"
    label = "Tesseract"

    def __init__(self, cmd: str | None = None) -> None:
        self._cmd = cmd or tesseract_cmd()
        self._langs: list[str] | None = None

    def available(self) -> bool:
        if self._cmd is None:
            return False
        ensure_tessdata_env()
        return True

    def languages(self) -> list[str]:
        if self._langs is not None:
            return list(self._langs)
        if not self.available():
            self._langs = []
            return []
        ensure_tessdata_env()
        try:
            proc = _run([str(self._cmd), "--list-langs"], timeout=20.0)
            langs = [ln.strip() for ln in (proc.stdout or "").splitlines()[1:] if ln.strip()]
        except Exception as exc:
            logger.warning("tesseract --list-langs failed: %s", exc)
            langs = []
        self._langs = langs
        return list(langs)

    def has_language(self, lang: str) -> bool:
        return lang in self.languages()

    def missing_languages(self, langs: str) -> list[str]:
        have = set(self.languages())
        return [l for l in langs.split("+") if l and l not in have]

    def install_hint(self, langs: str = "ara+fra") -> str:
        missing = self.missing_languages(langs)
        if not self.available():
            return ("tesseract not found: install it, then add the "
                    f"'{'+'.join(l for l in langs.split('+') if l)}' language packs "
                    "(Tessdata directory), or set TESSERACT_CMD.")
        if missing:
            return (f"tesseract language pack(s) missing: {', '.join(missing)}. "
                    f"Download {', '.join(missing)}.traineddata into the Tessdata folder "
                    "and restart PDFSurgeon.")
        return ""

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult:
        if not self.available():
            raise RuntimeError(self.install_hint(langs))
        missing = self.missing_languages(langs)
        if missing:
            raise RuntimeError(self.install_hint(langs))

        import pytesseract
        from PIL import Image

        ensure_tessdata_env()
        pytesseract.pytesseract.tesseract_cmd = str(self._cmd)
        if image.ndim == 2:
            pil = Image.fromarray(image)
        else:
            import cv2
            pil = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))

        started = time.monotonic()
        data = pytesseract.image_to_data(
            pil, lang=langs, output_type=pytesseract.Output.DICT,
            config="--psm 6 -c preserve_interword_spaces=1",
        )
        elapsed = time.monotonic() - started

        words: list[Word] = []
        confidences: list[float] = []
        n = len(data.get("text", []))
        for i in range(n):
            raw = (data["text"][i] or "").strip()
            if not raw:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1.0
            if conf < 0:
                continue
            x, y, w, h = (data["left"][i], data["top"][i], data["width"][i], data["height"][i])
            if w <= 0 or h <= 0:
                continue
            words.append(Word(
                text=raw,
                box=(float(x), float(y), float(x + w), float(y + h)),
                confidence=conf,
                line_id=int(data["line_num"][i]),
                block_id=int(data["block_num"][i]),
                paragraph_id=int(data["par_num"][i]),
            ))
            confidences.append(conf)

        return OCRResult(
            words=words, engine=self.name, langs=langs, elapsed=elapsed,
            mean_confidence=float(np.mean(confidences)) if confidences else 0.0,
        )


# ------------------------------------------------- optional lazy backends

class _LazyOptionalEngine:
    """Base for adapters whose import may be missing or slow."""

    name = ""
    label = ""
    _import_error: str = ""

    def __init__(self) -> None:
        self._ok: bool | None = None

    def _try_import(self) -> bool:
        raise NotImplementedError

    def available(self) -> bool:
        if self._ok is None:
            try:
                self._ok = self._try_import()
            except Exception as exc:
                self._import_error = f"{type(exc).__name__}: {exc}"
                self._ok = False
        return bool(self._ok)

    def languages(self) -> list[str]:
        return []

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult:
        raise RuntimeError(f"{self.label} is not available ({self._import_error or 'not installed'})")


class EasyOCREngine(_LazyOptionalEngine):
    name = "easyocr"
    label = "EasyOCR"

    def _try_import(self) -> bool:
        import easyocr  # noqa: F401
        return True

    def languages(self) -> list[str]:
        return ["ara", "fra", "en"]

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult:
        import cv2
        import easyocr

        wanted = [l for l in langs.split("+") if l]
        # EasyOCR uses ISO3 codes; map the ones we advertise.
        mapping = {"ara": "ar", "fra": "fr", "eng": "en"}
        ocr_langs = [mapping.get(l, l) for l in wanted]
        reader = easyocr.Reader(ocr_langs, gpu=False, verbose=False)
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if image.ndim == 3 else image
        started = time.monotonic()
        results = reader.readtext(rgb)
        elapsed = time.monotonic() - started

        words: list[Word] = []
        confidences: list[float] = []
        for idx, (pts, text, conf) in enumerate(results):
            text = (text or "").strip()
            if not text:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            box = (float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)))
            c = float(conf) * 100.0
            words.append(Word(text=text, box=box, confidence=c, line_id=idx, block_id=0))
            confidences.append(c)
        return OCRResult(words=words, engine=self.name, langs=langs, elapsed=elapsed,
                         mean_confidence=float(np.mean(confidences)) if confidences else 0.0)


class PaddleOCREngine(_LazyOptionalEngine):
    name = "paddleocr"
    label = "PaddleOCR"

    def _try_import(self) -> bool:
        # PaddleOCR performs a network check on import in some versions; guard it.
        import os
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        from paddleocr import PaddleOCR  # noqa: F401
        return True

    def languages(self) -> list[str]:
        return ["ara", "fra", "en"]

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult:
        from paddleocr import PaddleOCR

        wanted = [l for l in langs.split("+") if l]
        lang = "ar" if "ara" in wanted else ("fr" if "fra" in wanted else "en")
        started = time.monotonic()
        ocr = PaddleOCR(use_angle_cls=True, lang=lang, show_log=False)
        rgb = image if image.ndim == 3 else np.stack([image] * 3, axis=-1)
        import cv2
        rgb = cv2.cvtColor(rgb, cv2.COLOR_BGR2RGB)
        raw = ocr.ocr(rgb, cls=True)
        elapsed = time.monotonic() - started

        words: list[Word] = []
        confidences: list[float] = []
        page = raw[0] if raw and isinstance(raw[0], list) else raw
        for idx, item in enumerate(page or []):
            try:
                pts, (text, conf) = item[0], item[1]
            except (TypeError, ValueError, IndexError):
                continue
            text = (text or "").strip()
            if not text:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            c = float(conf) * 100.0
            words.append(Word(text=text,
                              box=(float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))),
                              confidence=c, line_id=idx))
            confidences.append(c)
        return OCRResult(words=words, engine=self.name, langs=langs, elapsed=elapsed,
                         mean_confidence=float(np.mean(confidences)) if confidences else 0.0)


class SuryaEngine(_LazyOptionalEngine):
    name = "surya"
    label = "Surya"

    def _try_import(self) -> bool:
        from surya.recognition import RecognitionPredictor  # noqa: F401
        return True

    def languages(self) -> list[str]:
        return ["ar", "fra", "en"]

    def recognize(self, image: np.ndarray, langs: str = "ara+fra") -> OCRResult:
        from PIL import Image as PILImage
        from surya.recognition import RecognitionPredictor

        started = time.monotonic()
        predictor = RecognitionPredictor()
        pil = PILImage.fromarray(image if image.ndim == 2 else
                                 __import__("cv2").cvtColor(image, __import__("cv2").COLOR_BGR2RGB))
        predictions = predictor([pil])
        elapsed = time.monotonic() - started

        words: list[Word] = []
        confidences: list[float] = []
        lines = getattr(predictions[0], "lines", []) or []
        for li, line in enumerate(lines):
            text = (getattr(line, "text", "") or "").strip()
            if not text:
                continue
            bbox = getattr(line, "bbox", None)
            if bbox is None:
                continue
            words.append(Word(text=text,
                              box=(float(bbox.x0), float(bbox.y0), float(bbox.x1), float(bbox.y1)),
                              confidence=80.0, line_id=li))
            confidences.append(80.0)
        return OCRResult(words=words, engine=self.name, langs=langs, elapsed=elapsed,
                         mean_confidence=float(np.mean(confidences)) if confidences else 0.0)


# ------------------------------------------------------------- registry

def available_engines() -> list[OCREngine]:
    """Return every engine that can run right now (checked, never raising)."""
    engines: list[OCREngine] = [TesseractEngine()]
    # Les moteurs lourds (EasyOCR/Paddle/Surya) importent torch au premier probe
    # et peuvent bloquer le demarrage plusieurs minutes. Opt-in explicite.
    if os.environ.get("PDFSURGEON_HEAVY_OCR") != "1":
        return engines
    for cls in (EasyOCREngine, PaddleOCREngine, SuryaEngine):
        try:
            inst = cls()
            if inst.available():
                engines.append(inst)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("%s probe failed: %s", cls.__name__, exc)
    return engines


def get_engine(name: str | None = None) -> OCREngine:
    """Fetch an engine by name, defaulting to Tesseract when present."""
    engines = available_engines()
    if name:
        for e in engines:
            if e.name == name:
                return e
        logger.warning("Requested OCR engine %r unavailable; using %s", name, engines[0].name)
    return engines[0]


def health() -> dict:
    """Capability report for ``/api/health`` and the UI banner."""
    engines = available_engines()
    tess = next((e for e in engines if isinstance(e, TesseractEngine)), None)
    langs = tess.languages() if tess else []
    return {
        "ocr": {
            "available": bool(engines),
            "engines": [{"name": e.name, "label": e.label} for e in engines],
            "default": engines[0].name if engines else None,
            "tesseract": {
                "found": bool(tess and tess.available()),
                "path": tess._cmd if tess else None,
                "languages": langs,
                "has_ara": "ara" in langs,
                "has_fra": "fra" in langs,
                "hint": tess.install_hint("ara+fra") if tess else "tesseract not installed",
            },
        }
    }


# ---------------------------------------------------- Arabic normalisation

_DIACRITICS = re.compile(
    "[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u08D3-\u08FF\u06DF\u06E0]"
)
_TATWEEL = "\u0640"
_ALEF_VARIANTS = str.maketrans({
    "\u0622": "\u0627", "\u0623": "\u0627", "\u0625": "\u0627",
    "\u0671": "\u0627", "\u0672": "\u0627", "\u0673": "\u0627",
    "\u0675": "\u0627",
})
_YEH_VARIANTS = str.maketrans({
    "\u0649": "\u064A", "\u0626": "\u064A", "\u06CC": "\u064A",
    "\u06D2": "\u064A",
})
_TEH_MARBUTA = str.maketrans({"\u0629": "\u0647", "\u06C0": "\u0647"})
_ARABIC_INDIC_DIGITS = str.maketrans({
    "\u0660": "0", "\u0661": "1", "\u0662": "2", "\u0663": "3", "\u0664": "4",
    "\u0665": "5", "\u0666": "6", "\u0667": "7", "\u0668": "8", "\u0669": "9",
    "\u06F0": "0", "\u06F1": "1", "\u06F2": "2", "\u06F3": "3", "\u06F4": "4",
    "\u06F5": "5", "\u06F6": "6", "\u06F7": "7", "\u06F8": "8", "\u06F9": "9",
})


def normalize_arabic(text: str, *, digits: bool = True, diacritics: bool = True,
                     alef: bool = True, teh_marbuta: bool = True,
                     yeh: bool = True, tatweel: bool = True) -> str:
    """Fold Arabic text to a canonical search form.

    Removes harakat and tatweel, unifies alef/yeh/teh-marbuta variants and
    optionally maps Arabic-Indic digits to ASCII, so that searching for
    ``السلام`` finds ``السَّلامُ`` and ``٢٠٢٦`` finds ``2026``.
    """
    if not text:
        return text
    out = unicodedata.normalize("NFC", text)
    if diacritics:
        out = _DIACRITICS.sub("", out)
        out = "".join(c for c in out if unicodedata.category(c) != "Mn")
    if tatweel:
        out = out.replace(_TATWEEL, "")
    if alef:
        out = out.translate(_ALEF_VARIANTS)
    if yeh:
        out = out.translate(_YEH_VARIANTS)
    if teh_marbuta:
        out = out.translate(_TEH_MARBUTA)
    if digits:
        out = out.translate(_ARABIC_INDIC_DIGITS)
    return re.sub(r"\s+", " ", out).strip()


def is_arabic_char(ch: str) -> bool:
    cp = ord(ch)
    return (0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F
            or 0x08A0 <= cp <= 0x08FF or 0xFB50 <= cp <= 0xFDFF
            or 0xFE70 <= cp <= 0xFEFF)


def contains_arabic(text: str) -> bool:
    return any(is_arabic_char(c) for c in text)


def visual_to_logical(text: str) -> str:
    """Best-effort reversal of a visual-order Arabic run back to logical order.

    Used only as a fallback for legacy PDFs whose extraction is already in
    visual order; normal documents never need it.
    """
    if not contains_arabic(text):
        return text
    try:
        from bidi.algorithm import get_display  # noqa: F401
    except Exception:
        pass
    # Reverse only the Arabic runs, leaving Latin/digit runs untouched.
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if is_arabic_char(text[i]):
            j = i
            while j < n and (is_arabic_char(text[j]) or text[j].isspace()):
                j += 1
            run = text[i:j].rstrip()
            out.append(run[::-1])
            out.append(text[i + len(run):j])
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


# ------------------------------------------------------- invisible text layer

def inject_text_layer(page, words: Iterable[Word], font_file: Path | str,
                      fontname: str = "ocr", render_mode: int = 3) -> int:
    """Write OCR words onto ``page`` as invisible (render mode 3) text.

    Keeps a scanned document searchable/selectable after edits without changing
    a single visible pixel.  Returns the number of words written.
    """
    import pymupdf

    written = 0
    font_file = Path(font_file)
    if not font_file.exists():
        logger.warning("OCR font missing: %s", font_file)
        return 0

    page.insert_font(fontname=fontname, fontfile=str(font_file))
    for word in words:
        if not word.text.strip():
            continue
        x0, y0, x1, y1 = word.box
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            continue
        # Scale the nominal size so the invisible line matches the box height.
        size = max(4.0, (y1 - y0) * 0.80)
        try:
            page.insert_text(
                pymupdf.Point(x0, y1 - (y1 - y0) * 0.18),
                word.text, fontname=fontname, fontsize=size,
                render_mode=render_mode, color=(0, 0, 0),
            )
            written += 1
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("insert_text failed for %r: %s", word.text, exc)
    return written


def preprocess_for_ocr(image: np.ndarray, *, deskew: bool = True,
                       denoise: bool = True, threshold: bool = True,
                       target_dpi: int = 300) -> np.ndarray:
    """Denoise / deskew / threshold a scan to maximise OCR accuracy.

    Arabic benefits strongly from a clean binarisation because broken glyph
    joins are the main source of substitution errors.
    """
    import cv2

    out = image
    gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY) if out.ndim == 3 else out.copy()

    if denoise:
        gray = cv2.fastNlMeansDenoising(gray, None, h=8, templateWindowSize=7,
                                        searchWindowSize=21)

    if deskew:
        angle = _estimate_page_skew(gray)
        if abs(angle) > 0.15:
            h, w = gray.shape[:2]
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
            gray = cv2.warpAffine(gray, matrix, (w, h), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REPLICATE)

    if threshold:
        # Otsu, then a light morphological close to re-join broken Arabic joins.
        _, gray = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
        gray = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel, iterations=1)

    return gray


def _estimate_page_skew(gray: np.ndarray) -> float:
    """Horizontal-projection skew search over +/-3 degrees."""
    import cv2

    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Thin horizontally so projection peaks are sharp.
    h, w = binary.shape[:2]
    if h < 16 or w < 16:
        return 0.0
    best_angle, best_score = 0.0, -1.0
    for angle in np.arange(-3.0, 3.01, 0.25):
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        rot = cv2.warpAffine(binary, matrix, (w, h), flags=cv2.INTER_NEAREST,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        projection = rot.sum(axis=1).astype(np.float64)
        score = float(np.var(projection))
        if score > best_score:
            best_score, best_angle = score, float(angle)
    return best_angle


def group_into_paragraphs(words: Sequence[Word]) -> list[list[Word]]:
    """Public helper used by the editor and the batch replace preview."""
    if not words:
        return []
    temp = OCRResult(words=list(words))
    return temp.paragraphs()


def words_in_box(words: Sequence[Word], box: Sequence[float],
                 tolerance: float = 4.0) -> list[Word]:
    """Return words overlapping ``box`` (image pixel coordinates)."""
    x0, y0, x1, y1 = box
    out = []
    for w in words:
        wx0, wy0, wx1, wy1 = w.box
        if wx1 < x0 - tolerance or wx0 > x1 + tolerance:
            continue
        if wy1 < y0 - tolerance or wy0 > y1 + tolerance:
            continue
        out.append(w)
    return out
