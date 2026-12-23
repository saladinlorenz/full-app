"""Native (born-digital) PDF text editing.

Pipeline for every text change:

  1. extract  -- ``page.get_text("rawdict")`` -> lines / spans / chars
  2. hit-test -- a click becomes a word, a word becomes its line + style
  3. redact   -- real content removal (``add_redact_annot`` + ``apply_redactions``)
  4. reinsert -- ``page.insert_htmlbox`` (HarfBuzz shaping: RTL-safe, shaped)

All coordinates are in the *unrotated* page space, which is what PyMuPDF uses
for text extraction, redaction rectangles and content insertion alike.  The
visual helpers at the bottom convert to/from the rendered preview the browser
clicks on.

A safety net re-extracts the page right after redaction: any character that
disappeared outside the requested rectangles (PDF producers sometimes share one
text-showing operator between lines) is put back automatically.
"""
from __future__ import annotations

import html as html_mod
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import pymupdf

from .fonts import FontRegistry, has_arabic, script_of_char

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ constants

FLAG_SUPERSCRIPT = getattr(pymupdf, "TEXT_FONT_SUPERSCRIPT", 1)
FLAG_ITALIC = getattr(pymupdf, "TEXT_FONT_ITALIC", 2)
FLAG_SERIFED = getattr(pymupdf, "TEXT_FONT_SERIFED", 4)
FLAG_MONOSPACED = getattr(pymupdf, "TEXT_FONT_MONOSPACED", 8)
FLAG_BOLD = getattr(pymupdf, "TEXT_FONT_BOLD", 16)

REDACT_IMAGE_NONE = getattr(pymupdf, "PDF_REDACT_IMAGE_NONE", 0)
REDACT_LINE_ART_NONE = getattr(pymupdf, "PDF_REDACT_LINE_ART_NONE", 0)
REDACT_LINE_ART_REMOVE = getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_ALL", 2)
REDACT_TEXT_REMOVE = getattr(pymupdf, "PDF_REDACT_TEXT_REMOVE", 0)

# Gap (relative to font size) that is read as a word separator when a producer
# does not emit an explicit space character.
_WORD_GAP = 0.22


# --------------------------------------------------------------- data types

@dataclass(frozen=True)
class CharInfo:
    text: str
    bbox: tuple[float, float, float, float]
    span: int  # index into LineInfo.spans


@dataclass
class SpanInfo:
    index: int
    text: str
    bbox: tuple[float, float, float, float]
    font: str
    size: float
    flags: int
    color: int
    ascender: float | None = None
    descender: float | None = None

    @property
    def bold(self) -> bool:
        return bool(self.flags & FLAG_BOLD) or "bold" in self.font.lower()

    @property
    def italic(self) -> bool:
        low = self.font.lower()
        return bool(self.flags & FLAG_ITALIC) or "italic" in low or "oblique" in low

    @property
    def monospaced(self) -> bool:
        return bool(self.flags & FLAG_MONOSPACED)

    @property
    def serifed(self) -> bool:
        return bool(self.flags & FLAG_SERIFED)


@dataclass
class WordInfo:
    text: str
    bbox: tuple[float, float, float, float]
    char_start: int
    char_end: int
    span: int


@dataclass
class LineInfo:
    index: int
    block: int
    line_in_block: int
    bbox: tuple[float, float, float, float]
    spans: list[SpanInfo]
    chars: list[CharInfo]
    text: str
    words: list[WordInfo]
    text_to_char: list[int]  # text index -> char index

    @property
    def rtl(self) -> bool:
        return has_arabic(self.text)

    @property
    def size(self) -> float:
        return max((s.size for s in self.spans), default=12.0)


@dataclass
class PageText:
    page_index: int
    lines: list[LineInfo]
    width: float
    height: float

    # ------------------------------------------------------------ hit-testing

    def word_at(self, x: float, y: float, tolerance: float = 3.0) -> tuple[int, int] | None:
        """Return ``(line_index, word_index)`` for a point in page coordinates."""
        best: tuple[float, int, int] | None = None
        for li, line in enumerate(self.lines):
            lx0, ly0, lx1, ly1 = line.bbox
            if not (lx0 - tolerance <= x <= lx1 + tolerance
                    and ly0 - tolerance <= y <= ly1 + tolerance):
                continue
            for wi, word in enumerate(line.words):
                wx0, wy0, wx1, wy1 = word.bbox
                if wx0 - 1 <= x <= wx1 + 1 and wy0 - 1 <= y <= wy1 + 1:
                    return (li, wi)
                cx, cy = (wx0 + wx1) / 2.0, (wy0 + wy1) / 2.0
                d = (cx - x) ** 2 + (cy - y) ** 2
                if best is None or d < best[0]:
                    best = (d, li, wi)
        if best is not None and best[0] <= (tolerance * 4) ** 2:
            return (best[1], best[2])
        return None

    def line_at(self, x: float, y: float, tolerance: float = 4.0) -> int | None:
        for li, line in enumerate(self.lines):
            x0, y0, x1, y1 = line.bbox
            if x0 - tolerance <= x <= x1 + tolerance and y0 - tolerance <= y <= y1 + tolerance:
                return li
        return None

    # ---------------------------------------------------------------- search

    def find(self, query: str, opts: "SearchOptions | None" = None) -> list["Match"]:
        opts = opts or SearchOptions()
        if not query:
            return []
        out: list[Match] = []
        try:
            pattern = re.compile(query) if opts.regex else None
        except re.error as exc:
            logger.warning("Invalid regex %r: %s", query, exc)
            pattern = None
        needle = None if pattern else fold_text(
            query, arabic=opts.arabic_folding, accents=opts.strip_accents,
            case=not opts.case_sensitive,
        )[0]
        for line in self.lines:
            if not line.text:
                continue
            folded, f2c = fold_text(
                line.text, arabic=opts.arabic_folding, accents=opts.strip_accents,
                case=not opts.case_sensitive,
            )
            if not folded:
                continue
            spans_found: list[tuple[int, int]] = []
            if pattern is not None:
                for m in pattern.finditer(folded):
                    spans_found.append((m.start(), m.end()))
            elif needle:
                start = 0
                while True:
                    i = folded.find(needle, start)
                    if i < 0:
                        break
                    spans_found.append((i, i + len(needle)))
                    start = i + max(1, len(needle))
            for a, b in spans_found:
                if a >= b:
                    continue
                if opts.whole_word and not _is_whole_word(folded, a, b):
                    continue
                # folded index -> line.text index -> char index
                ta, tb = f2c[a], f2c[b - 1] + 1
                ca, cb = line.text_to_char[ta], line.text_to_char[tb - 1] + 1
                out.append(Match(
                    line_index=line.index,
                    char_start=ca,
                    char_end=cb,
                    text="".join(c.text for c in line.chars[ca:cb]),
                    bbox=_union([c.bbox for c in line.chars[ca:cb]]) or line.bbox,
                ))
                if len(out) >= opts.limit:
                    return out
        return out


@dataclass
class Match:
    line_index: int
    char_start: int
    char_end: int
    text: str
    bbox: tuple[float, float, float, float]


@dataclass
class SearchOptions:
    case_sensitive: bool = False
    arabic_folding: bool = True   # harakat, alef/yeh variants, Arabic digits
    strip_accents: bool = False   # e -> e, a -> a
    whole_word: bool = False
    regex: bool = False
    limit: int = 5000


# ------------------------------------------------------------- text folding

_ALEF_FOLD = str.maketrans({
    "\u0622": "\u0627", "\u0623": "\u0627", "\u0625": "\u0627",
    "\u0671": "\u0627", "\u0672": "\u0627", "\u0673": "\u0627", "\u0675": "\u0627",
})
_YEH_FOLD = str.maketrans({
    "\u0649": "\u064A", "\u0626": "\u064A", "\u06CC": "\u064A", "\u06D2": "\u064A",
})
_TEH_FOLD = str.maketrans({"\u0629": "\u0647", "\u06C0": "\u0647"})
_DIGIT_FOLD = str.maketrans({
    **{0x0660 + i: ord(str(i)) for i in range(10)},
    **{0x06F0 + i: ord(str(i)) for i in range(10)},
})
_ARABIC_MARKS = (
    "\u0610\u0611\u0612\u0613\u0614\u0615\u0616\u0617\u0618\u0619\u061A"
    "\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652\u0653\u0654\u0655"
    "\u0656\u0657\u0658\u0659\u065A\u065B\u065C\u065D\u065E\u065F\u0670"
    "\u06D6\u06D7\u06D8\u06D9\u06DA\u06DB\u06DC\u06DF\u06E0\u06E1\u06E2"
    "\u06E3\u06E4\u06E5\u06E6\u06E7\u06E8\u06E9\u06EA\u06EB\u06EC\u06ED"
    "\u08D3\u08D4\u08D5\u08D6\u08D7\u08D8\u08D9\u08DA\u08DB\u08DC\u08DD"
    "\u08DE\u08DF\u08E0\u08E1\u08E2\u08E3\u08E4\u08E5\u08E6\u08E7\u08E8"
    "\u08E9\u08EA\u08EB\u08EC\u08ED\u08EE\u08EF\u08F0\u08F1\u08F2\u08F3"
)


def fold_text(text: str, *, arabic: bool = True, accents: bool = False,
              case: bool = True) -> tuple[str, list[int]]:
    """Fold ``text`` into a search form.

    Returns ``(folded, map)`` where ``map[i]`` is the index in ``text`` of the
    character that produced ``folded[i]``.  Whitespace collapses to a single
    space so ``a  b`` still matches ``a b``.
    """
    out: list[str] = []
    idx: list[int] = []
    last_space = True  # leading whitespace is dropped
    for i, ch in enumerate(text):
        if ch.isspace() or ch in "\r\n\t\u00a0":
            if not last_space:
                out.append(" ")
                idx.append(i)
                last_space = True
            continue
        last_space = False
        pieces: list[str] = []
        if arabic and ch in _ARABIC_MARKS:
            continue
        if arabic:
            ch = ch.translate(_ALEF_FOLD).translate(_YEH_FOLD).translate(_TEH_FOLD).translate(_DIGIT_FOLD)
            if ch == "\u0640":  # tatweel
                continue
        if accents:
            dec = unicodedata.normalize("NFD", ch)
            dec = "".join(c for c in dec if unicodedata.category(c) != "Mn")
            if not dec:
                continue
            ch = dec
        if case:
            low = ch.lower()
            if len(low) == 1:
                ch = low
        for piece in ch:
            out.append(piece)
            idx.append(i)
    return "".join(out), idx


def _is_whole_word(folded: str, a: int, b: int) -> bool:
    def wordish(c: str) -> bool:
        return c.isalnum() or c in "_'-"
    if a > 0 and wordish(folded[a - 1]):
        return False
    if b < len(folded) and wordish(folded[b]):
        return False
    return True


# ---------------------------------------------------------------- extraction

def extract_page_text(page, page_index: int | None = None) -> PageText:
    """Build the line/word/char model of ``page`` (unrotated coordinates)."""
    raw = page.get_text("rawdict")
    lines: list[LineInfo] = []
    idx = 0
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for li, ldata in enumerate(block.get("lines", [])):
            spans: list[SpanInfo] = []
            chars: list[CharInfo] = []
            text_parts: list[str] = []
            text_to_char: list[int] = []
            for sdata in ldata.get("spans", []):
                sindex = len(spans)
                spans.append(SpanInfo(
                    index=sindex,
                    text=sdata.get("text", ""),
                    bbox=tuple(sdata.get("bbox", (0, 0, 0, 0))),
                    font=sdata.get("font", "") or "",
                    size=float(sdata.get("size", 12.0)),
                    flags=int(sdata.get("flags", 0)),
                    color=int(sdata.get("color", 0)),
                    ascender=sdata.get("ascender"),
                    descender=sdata.get("descender"),
                ))
                for cdata in sdata.get("chars", []):
                    ct = cdata.get("c", "")
                    cb = tuple(cdata.get("bbox", (0, 0, 0, 0)))
                    chars.append(CharInfo(text=ct, bbox=cb, span=sindex))
                    text_parts.append(ct)
                    text_to_char.extend([len(chars) - 1] * len(ct))
            if not chars:
                continue
            text = "".join(text_parts)
            bbox = tuple(ldata.get("bbox") or _union([c.bbox for c in chars]) or (0, 0, 0, 0))
            line = LineInfo(
                index=idx,
                block=int(block.get("number", 0) or 0),
                line_in_block=li,
                bbox=bbox,
                spans=spans,
                chars=chars,
                text=text,
                words=[],
                text_to_char=text_to_char,
            )
            line.words = _group_words(line)
            lines.append(line)
            idx += 1
    return PageText(
        page_index=page.number if page_index is None else page_index,
        lines=lines,
        width=page.rect.width,
        height=page.rect.height,
    )


def _group_words(line: LineInfo) -> list[WordInfo]:
    words: list[WordInfo] = []
    rtl = line.rtl
    size = line.size
    gap_limit = max(0.9, _WORD_GAP * size)
    i, n = 0, len(line.chars)
    while i < n:
        ch = line.chars[i]
        if not ch.text or ch.text.isspace():
            i += 1
            continue
        j = i + 1
        while j < n:
            c = line.chars[j]
            if not c.text or c.text.isspace():
                break
            prev = line.chars[j - 1]
            # Distance between the two glyph boxes, direction agnostic.
            gap = max(c.bbox[0] - prev.bbox[2], prev.bbox[0] - c.bbox[2])
            if gap > gap_limit:
                break
            j += 1
        seg = line.chars[i:j]
        words.append(WordInfo(
            text="".join(c.text for c in seg),
            bbox=_union([c.bbox for c in seg]) or seg[0].bbox,
            char_start=i,
            char_end=j,
            span=seg[0].span,
        ))
        i = j
    return words


def _union(boxes: Iterable[Sequence[float]]) -> tuple[float, float, float, float] | None:
    it = iter(boxes)
    try:
        x0, y0, x1, y1 = next(it)
    except StopIteration:
        return None
    for bx0, by0, bx1, by1 in it:
        x0, y0 = min(x0, bx0), min(y0, by0)
        x1, y1 = max(x1, bx1), max(y1, by1)
    return (float(x0), float(y0), float(x1), float(y1))


# ------------------------------------------------------------------- styles

_STYLE_TOKENS = re.compile(
    r"(?:[-_ ]?(?:Regular|Bold|Italic|Oblique|Roman|MT|PS|PSMT|Std|Type1|BoldItalic|ItalicBold))+$",
    re.IGNORECASE,
)


def clean_font_name(name: str) -> str:
    """Strip subset tags and trailing style tokens (``ArialMT`` -> ``Arial``)."""
    if not name:
        return ""
    name = name.split("+", 1)[-1].replace(" ", "")
    prev = None
    while prev != name:
        prev = name
        name = _STYLE_TOKENS.sub("", name)
    return name


@dataclass
class TextStyle:
    family: str | None = None
    size: float = 12.0
    weight: int = 400
    style: str = "normal"
    color: tuple[int, int, int] = (0, 0, 0)
    rtl: bool = False
    mono: bool = False
    serif: bool | None = None
    source_font: str = ""


def style_from_span(span: SpanInfo, rtl: bool = False) -> TextStyle:
    c = span.color
    return TextStyle(
        family=clean_font_name(span.font) or None,
        size=max(4.0, span.size),
        weight=700 if span.bold else 400,
        style="italic" if span.italic else "normal",
        color=((c >> 16) & 255, (c >> 8) & 255, c & 255),
        rtl=rtl,
        mono=span.monospaced,
        serif=True if span.serifed else None,
        source_font=span.font,
    )


def dominant_span(line: LineInfo, char_start: int = 0, char_end: int | None = None) -> SpanInfo:
    """Span covering most characters of the range (falls back to the largest)."""
    char_end = len(line.chars) if char_end is None else char_end
    counts: dict[int, int] = {}
    for c in line.chars[char_start:char_end]:
        counts[c.span] = counts.get(c.span, 0) + 1
    if not counts:
        return line.spans[0]
    best = max(counts.items(), key=lambda kv: kv[1])[0]
    return line.spans[best]


def line_style(line: LineInfo, char_start: int = 0, char_end: int | None = None) -> TextStyle:
    style = style_from_span(dominant_span(line, char_start, char_end), rtl=line.rtl)
    # Mixed lines: keep the dominant colour/size but never lose the RTL flag.
    style.rtl = line.rtl
    return style


def infer_align(page, line: LineInfo, rtl: bool) -> str:
    """Choose CSS alignment: RTL lines are right-aligned, centred titles detected."""
    if rtl:
        return "right"
    rot = int(getattr(page, "rotation", 0)) % 360
    pw, ph = page.rect.width, page.rect.height
    if rot in (90, 270):
        pw, ph = ph, pw
    lw = line.bbox[2] - line.bbox[0]
    cx = (line.bbox[0] + line.bbox[2]) / 2.0
    if lw < 0.8 * pw and abs(cx - pw / 2.0) < 0.05 * pw:
        return "center"
    return "left"


# ------------------------------------------------------------ HTML building

def _html_escape(text: str) -> str:
    return html_mod.escape(text, quote=False).replace("\n", "<br/>")


def build_html(text: str, style: TextStyle, align: str | None = None) -> str:
    align = align or ("right" if style.rtl else "left")
    direction = "rtl" if style.rtl else "ltr"
    color = "rgb(%d,%d,%d)" % tuple(style.color)
    return (
        f'<div style="direction:{direction}; text-align:{align}; color:{color}; '
        f'font-size:{style.size:g}px; line-height:1.0;">{_html_escape(text)}</div>'
    )


def _font_archive(registry: FontRegistry) -> pymupdf.Archive:
    arch = pymupdf.Archive(str(registry.fonts_dir))
    try:
        if registry.cache_dir.exists():
            arch.add(str(registry.cache_dir))
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("Could not add %s to archive: %s", registry.cache_dir, exc)
    return arch


def build_css(registry: FontRegistry, text: str, style: TextStyle) -> tuple[str, list[str]]:
    """CSS for ``text`` plus the list of codepoints the chosen fonts cannot draw."""
    css, match = registry.css_for_text(
        text,
        family=style.family,
        weight=style.weight,
        style=style.style,
        font_size=style.size,
    )
    missing = [chr(cp) for cp in match.missing_codepoints if cp]
    return css, missing


# --------------------------------------------------------------- edit engine

@dataclass
class PendingInsert:
    """One piece of text to write back after redaction."""

    rect: tuple[float, float, float, float]       # where to insert
    redact_rect: tuple[float, float, float, float]  # what to remove first
    text: str
    style: TextStyle
    align: str | None = None
    restore_text: str | None = None  # original text, re-inserted if the new one does not fit
    scale_low: float = 0.4
    label: str = ""


@dataclass
class EditResult:
    index: int
    rect: tuple[float, float, float, float]
    inserted: bool = False
    deleted: bool = False
    restored: bool = False
    scale: float = 1.0
    spare_height: float = 0.0
    missing_glyphs: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class ApplyReport:
    edits: list[EditResult] = field(default_factory=list)
    restored_runs: int = 0
    warnings: list[str] = field(default_factory=list)


def apply_edits(
    page,
    registry: FontRegistry,
    inserts: Sequence[PendingInsert],
    *,
    page_text: PageText | None = None,
    remove_graphics: bool = False,
) -> ApplyReport:
    """Redact every requested rectangle, then write the replacement texts.

    ``page_text`` must be the extraction from *before* redaction; it feeds the
    safety net that restores any character removed outside the requested area.
    """
    inserts = list(inserts)
    report = ApplyReport()
    if not inserts:
        return report
    if page_text is None:
        page_text = extract_page_text(page)

    for ins in inserts:
        r = ins.redact_rect
        if r[2] - r[0] <= 0 or r[3] - r[1] <= 0:
            continue
        page.add_redact_annot(pymupdf.Rect(*r), fill=None, cross_out=False)
    page.apply_redactions(
        images=REDACT_IMAGE_NONE,
        graphics=REDACT_LINE_ART_REMOVE if remove_graphics else REDACT_LINE_ART_NONE,
        text=REDACT_TEXT_REMOVE,
    )

    # -- safety net: anything that vanished outside our rectangles goes back --
    try:
        after = extract_page_text(page)
        restores = _casualty_restores(page_text, after, [i.redact_rect for i in inserts])
        if restores:
            report.restored_runs = len(restores)
            report.warnings.append(
                f"{len(restores)} neighbouring text run(s) were caught by the redaction "
                "and have been restored automatically"
            )
            report.edits.extend(_insert_all(page, registry, restores))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Post-redaction safety net failed: %s", exc)
        report.warnings.append(f"safety net unavailable: {exc}")

    report.edits.extend(_insert_all(page, registry, inserts))
    return report


def _insert_all(page, registry: FontRegistry, inserts: Sequence[PendingInsert]) -> list[EditResult]:
    archive = _font_archive(registry)
    out: list[EditResult] = []
    for i, ins in enumerate(inserts):
        res = EditResult(index=i, rect=ins.rect)
        if not ins.text.strip():
            res.inserted = True
            res.deleted = True
            out.append(res)
            continue
        css, missing = build_css(registry, ins.text, ins.style)
        if missing:
            res.missing_glyphs = "".join(dict.fromkeys(missing))
            res.warnings.append(
                "No bundled glyph for: " + ", ".join(dict.fromkeys(missing))
                + " (a fallback font may show a placeholder)"
            )
        rect = pymupdf.Rect(*ins.rect)
        html = build_html(ins.text, ins.style, ins.align)
        try:
            spare, scale = page.insert_htmlbox(
                rect, html, css=css, scale_low=ins.scale_low, archive=archive, overlay=True,
            )
        except Exception as exc:
            logger.error("insert_htmlbox failed: %s", exc)
            spare, scale = -1, 0.0
        if spare < 0:
            # Never lose text: put the original back, unlimited shrink allowed.
            if ins.restore_text:
                try:
                    r_css, _ = build_css(registry, ins.restore_text, ins.style)
                    r_html = build_html(ins.restore_text, ins.style, ins.align)
                    r_spare, r_scale = page.insert_htmlbox(
                        rect, r_html, css=r_css, scale_low=0.0, archive=archive, overlay=True,
                    )
                    if r_spare >= 0:
                        res.restored = True
                        res.warnings.append(
                            "New text did not fit; the original text was kept. "
                            "Try the line editor or shorter wording."
                        )
                    else:  # pragma: no cover - original always fits
                        res.warnings.append("Could not restore the original text either.")
                except Exception as exc:  # pragma: no cover - defensive
                    res.warnings.append(f"restore failed: {exc}")
            else:
                res.warnings.append("Text did not fit in the target rectangle.")
            res.inserted = False
            res.scale = float(scale)
        else:
            res.inserted = True
            res.scale = float(scale)
            res.spare_height = float(spare)
            if scale < 0.97:
                res.warnings.append(f"Text scaled down to {scale * 100:.0f}% to fit.")
        out.append(res)
    return out


def _casualty_restores(before: PageText, after: PageText,
                       redact_rects: Sequence[tuple[float, float, float, float]],
                       tolerance: float = 2.0) -> list[PendingInsert]:
    """Rebuild text that redaction removed although we never asked for it."""
    if not redact_rects:
        return []
    # Index surviving characters by (text, rounded centre).
    alive: dict[tuple[str, int, int], list[tuple[float, float, float, float]]] = {}
    for line in after.lines:
        for c in line.chars:
            if not c.text.strip():
                continue
            key = (c.text, int(round((c.bbox[0] + c.bbox[2]) / 2.0)),
                   int(round((c.bbox[1] + c.bbox[3]) / 2.0)))
            alive.setdefault(key, []).append(c.bbox)

    def survived(c: CharInfo) -> bool:
        key = (c.text, int(round((c.bbox[0] + c.bbox[2]) / 2.0)),
               int(round((c.bbox[1] + c.bbox[3]) / 2.0)))
        for box in alive.get(key, ()):
            if _overlap(c.bbox, box, tolerance):
                return True
        # Text-only match as a second chance (tiny drift on some producers).
        near = alive.get(key)
        if near is None:
            return any(k[0] == c.text for k in alive) and False
        return False

    def requested(c: CharInfo) -> bool:
        cx, cy = (c.bbox[0] + c.bbox[2]) / 2.0, (c.bbox[1] + c.bbox[3]) / 2.0
        for r in redact_rects:
            if r[0] - 0.6 <= cx <= r[2] + 0.6 and r[1] - 0.6 <= cy <= r[3] + 0.6:
                return True
        return False

    restores: list[PendingInsert] = []
    for line in before.lines:
        dead: list[int] = []
        for i, c in enumerate(line.chars):
            if not c.text or c.text.isspace():
                continue
            if not requested(c) and not survived(c):
                dead.append(i)
        if not dead:
            continue
        # Split into runs of adjacent, geometrically close characters.
        runs: list[list[int]] = [[dead[0]]]
        for i in dead[1:]:
            prev = line.chars[runs[-1][-1]]
            cur = line.chars[i]
            gap = max(cur.bbox[0] - prev.bbox[2], prev.bbox[0] - cur.bbox[2])
            if i == runs[-1][-1] + 1 and gap <= max(1.5, 0.6 * line.size):
                runs[-1].append(i)
            else:
                runs.append([i])
        for run in runs:
            span = line.spans[line.chars[run[0]].span]
            boxes = [line.chars[i].bbox for i in run]
            ub = _union(boxes)
            if ub is None:
                continue
            style = style_from_span(span, rtl=line.rtl)
            restores.append(PendingInsert(
                rect=(ub[0], line.bbox[1], ub[2], line.bbox[3]),
                redact_rect=ub,
                text="".join(line.chars[i].text for i in run),
                style=style,
                align="right" if line.rtl else "left",
                scale_low=0.0,
                label="restore",
            ))
    return restores


def _overlap(a: Sequence[float], b: Sequence[float], tol: float) -> bool:
    return not (a[2] < b[0] - tol or b[2] < a[0] - tol
                or a[3] < b[1] - tol or b[3] < a[1] - tol)


# ------------------------------------------------------------- public edits

def replace_word(
    page,
    registry: FontRegistry,
    page_text: PageText,
    line_index: int,
    word_index: int,
    new_text: str,
    *,
    align: str | None = None,
    remove_graphics: bool = False,
) -> ApplyReport:
    """Replace a single word in place, keeping the rest of the line untouched."""
    line = page_text.lines[line_index]
    word = line.words[word_index]
    wx0, wy0, wx1, wy1 = word.bbox
    redact = (wx0, wy0, wx1, wy1)
    insert_rect = (wx0, line.bbox[1], wx1, line.bbox[3])
    style = style_from_span(line.spans[word.span], rtl=line.rtl or has_arabic(new_text))
    ins = PendingInsert(
        rect=insert_rect,
        redact_rect=redact,
        text=new_text,
        style=style,
        align=align or ("right" if style.rtl else infer_align(page, line, style.rtl)),
        restore_text=word.text,
        scale_low=0.3,
        label="word",
    )
    return apply_edits(page, registry, [ins], page_text=page_text,
                       remove_graphics=remove_graphics)


def replace_line(
    page,
    registry: FontRegistry,
    page_text: PageText,
    line_index: int,
    new_text: str,
    *,
    align: str | None = None,
    remove_graphics: bool = False,
) -> ApplyReport:
    """Rewrite a whole line with ``new_text`` in the original line rectangle."""
    line = page_text.lines[line_index]
    style = line_style(line)
    redact = _union([c.bbox for c in line.chars]) or line.bbox
    ins = PendingInsert(
        rect=line.bbox,
        redact_rect=redact,
        text=new_text,
        style=style,
        align=align or infer_align(page, line, style.rtl),
        restore_text=line.text,
        scale_low=0.4,
        label="line",
    )
    return apply_edits(page, registry, [ins], page_text=page_text,
                       remove_graphics=remove_graphics)


# ------------------------------------------------------------ batch replace

@dataclass
class LineUpdate:
    page_index: int
    line_index: int
    old_text: str
    new_text: str
    match_count: int


def plan_batch_replace(
    page_texts: Sequence[PageText],
    query: str,
    replacement: str,
    opts: SearchOptions | None = None,
) -> list[LineUpdate]:
    """Compute every line that would change (used for preview and applying)."""
    opts = opts or SearchOptions()
    updates: list[LineUpdate] = []
    for pt in page_texts:
        matches = pt.find(query, opts)
        if not matches:
            continue
        by_line: dict[int, list[Match]] = {}
        for m in matches:
            by_line.setdefault(m.line_index, []).append(m)
        for line_index, ms in by_line.items():
            line = pt.lines[line_index]
            ms.sort(key=lambda m: m.char_start)
            parts: list[str] = []
            prev = 0
            for m in ms:
                if m.char_start < prev:  # overlapping regex matches
                    continue
                parts.append("".join(c.text for c in line.chars[prev:m.char_start]))
                parts.append(replacement)
                prev = m.char_end
            parts.append("".join(c.text for c in line.chars[prev:]))
            updates.append(LineUpdate(
                page_index=pt.page_index,
                line_index=line_index,
                old_text=line.text,
                new_text="".join(parts),
                match_count=len(ms),
            ))
    return updates


def apply_line_updates(
    page,
    registry: FontRegistry,
    page_text: PageText,
    updates: Sequence[LineUpdate],
    *,
    align: str | None = None,
    remove_graphics: bool = False,
) -> ApplyReport:
    """Apply planned line rewrites in a single redaction pass."""
    inserts: list[PendingInsert] = []
    for u in updates:
        if u.line_index >= len(page_text.lines):
            continue
        line = page_text.lines[u.line_index]
        style = line_style(line)
        redact = _union([c.bbox for c in line.chars]) or line.bbox
        inserts.append(PendingInsert(
            rect=line.bbox,
            redact_rect=redact,
            text=u.new_text,
            style=style,
            align=align or infer_align(page, line, style.rtl),
            restore_text=line.text,
            scale_low=0.4,
            label="batch",
        ))
    return apply_edits(page, registry, inserts, page_text=page_text,
                       remove_graphics=remove_graphics)


# ------------------------------------------------------- UI payload helpers

def lines_payload(page_text: PageText) -> list[dict]:
    """Line list for the editor sidebar (index, text, box, direction)."""
    return [
        {
            "index": ln.index,
            "text": ln.text,
            "bbox": [round(v, 2) for v in ln.bbox],
            "rtl": ln.rtl,
            "size": round(ln.size, 2),
            "words": len(ln.words),
        }
        for ln in page_text.lines
    ]


def word_payload(line: LineInfo, word_index: int) -> dict:
    w = line.words[word_index]
    return {
        "text": w.text,
        "bbox": [round(v, 2) for v in w.bbox],
        "line_index": line.index,
        "word_index": word_index,
        "line_text": line.text,
        "rtl": line.rtl,
    }


# ---------------------------------------------------- coordinate conversion

def visual_to_page(page, x: float, y: float) -> tuple[float, float]:
    """Rendered-preview coordinates (pixels of the preview image in points)
    -> unrotated page coordinates used by extraction and editing."""
    rot = int(getattr(page, "rotation", 0)) % 360
    if rot == 0:
        return (x, y)
    p = pymupdf.Point(x, y) * page.derotation_matrix
    return (p.x, p.y)


def page_to_visual(page, x: float, y: float) -> tuple[float, float]:
    rot = int(getattr(page, "rotation", 0)) % 360
    if rot == 0:
        return (x, y)
    p = pymupdf.Point(x, y) * page.rotation_matrix
    return (p.x, p.y)


def page_rect_to_visual(page, rect: Sequence[float]) -> tuple[float, float, float, float]:
    rot = int(getattr(page, "rotation", 0)) % 360
    if rot == 0:
        return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    r = pymupdf.Rect(*rect) * page.rotation_matrix
    return (r.x0, r.y0, r.x1, r.y1)


def visual_size(page) -> tuple[float, float]:
    """Size of the rendered preview in page points (rotation aware)."""
    rot = int(getattr(page, "rotation", 0)) % 360
    if rot in (90, 270):
        return (page.rect.height, page.rect.width)
    return (page.rect.width, page.rect.height)
