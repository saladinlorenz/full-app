"""Annotations: highlights, underlines, notes, stamps, drawings and images.

Coordinates are page points in the unrotated space (the same space text
extraction uses), so the backend converts preview clicks before calling in.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Sequence

import pymupdf

logger = logging.getLogger(__name__)

# Quads are accepted as (x0, y0, x1, y1) rectangles; PyMuPDF converts.
MARKUP_COLORS = {
    "yellow": (1.0, 0.92, 0.23),
    "green": (0.25, 0.85, 0.45),
    "pink": (1.0, 0.45, 0.65),
    "blue": (0.35, 0.65, 1.0),
    "white": (1.0, 1.0, 1.0),
}


@dataclass
class AnnotInfo:
    index: int
    type: str
    rect: tuple[float, float, float, float]
    content: str = ""
    author: str = ""
    color: tuple[float, float, float] | None = None


def _color(name_or_rgb) -> tuple[float, float, float]:
    if isinstance(name_or_rgb, str):
        return MARKUP_COLORS.get(name_or_rgb.lower(), MARKUP_COLORS["yellow"])
    vals = [float(v) for v in name_or_rgb][:3]
    if any(v > 1.0 for v in vals):
        vals = [v / 255.0 for v in vals]
    return (vals[0], vals[1], vals[2])


def add_highlight(page, quads: Sequence[Sequence[float]], color="yellow",
                  author: str = "", content: str = "") -> int:
    """Highlight rectangles (page points).  Returns the annotation count added."""
    if not quads:
        return 0
    rects = [pymupdf.Rect(*q) for q in quads]
    annot = page.add_highlight_annot(rects)
    annot.set_colors(stroke=_color(color))
    if author:
        annot.set_info(title=author)
    if content:
        annot.set_info(content=content)
    annot.update()
    return 1


def add_underline(page, quads: Sequence[Sequence[float]], color=(0, 0, 0),
                  author: str = "") -> int:
    if not quads:
        return 0
    annot = page.add_underline_annot([pymupdf.Rect(*q) for q in quads])
    annot.set_colors(stroke=_color(color))
    if author:
        annot.set_info(title=author)
    annot.update()
    return 1


def add_strikethrough(page, quads: Sequence[Sequence[float]], color=(0, 0, 0),
                      author: str = "") -> int:
    if not quads:
        return 0
    annot = page.add_strikeout_annot([pymupdf.Rect(*q) for q in quads])
    annot.set_colors(stroke=_color(color))
    if author:
        annot.set_info(title=author)
    annot.update()
    return 1


def add_note(page, rect: Sequence[float], text: str, author: str = "",
             color="yellow") -> int:
    """A sticky note (text popup)."""
    annot = page.add_text_annot(pymupdf.Point(rect[0], rect[1]), text)
    try:
        annot.set_colors(fill=_color(color))
    except Exception:  # pragma: no cover - older builds
        pass
    if author:
        annot.set_info(title=author)
    annot.update()
    return 1


def add_free_text(page, rect: Sequence[float], text: str, *,
                  fontsize: float = 11.0, color=(0, 0, 0),
                  fill=(1, 1, 1), fontname: str = "helv") -> int:
    """A visible text box drawn directly on the page (not a form field)."""
    page.add_freetext_annot(
        pymupdf.Rect(*rect), text,
        fontsize=fontsize, fontname=fontname,
        text_color=_color(color),
        fill_color=_color(fill),
        border_color=_color(fill),
        border_width=0.5,
    )
    return 1


def add_stamp(page, rect: Sequence[float], text: str, *,
              color=(0.8, 0.1, 0.1), fontsize: float | None = None) -> int:
    """A rubber-stamp style block: framed, centred, slightly transparent text."""
    r = pymupdf.Rect(*rect)
    fs = fontsize or max(8.0, min(r.height * 0.4, r.width / max(4, len(text)) * 1.7))
    page.add_freetext_annot(
        r, text,
        fontsize=fs, fontname="hebo",
        text_color=_color(color),
        fill_color=(1, 1, 1),
        border_color=_color(color),
        border_width=2.0,
        align=1,          # centred
        opacity=0.9,
    )
    return 1


def add_rectangle(page, rect: Sequence[float], *, color=(0.9, 0.1, 0.1),
                  width: float = 1.5, fill=None) -> int:
    """A vector rectangle (markup, not text)."""
    r = pymupdf.Rect(*rect)
    shape = page.new_shape()
    shape.draw_rect(r)
    shape.finish(color=_color(color), width=width,
                 fill=_color(fill) if fill is not None else None)
    shape.commit()
    return 1


def add_line(page, p0: Sequence[float], p1: Sequence[float], *,
             color=(0.9, 0.1, 0.1), width: float = 1.5, arrows: bool = False) -> int:
    shape = page.new_shape()
    a = pymupdf.Point(p0[0], p0[1])
    b = pymupdf.Point(p1[0], p1[1])
    shape.draw_line(a, b)
    if arrows:
        shape.draw_polyline(_arrow_head(a, b))
        shape.finish(color=_color(color), width=width, fill=_color(color))
        shape.draw_line(a, b)
        shape.finish(color=_color(color), width=width)
    else:
        shape.finish(color=_color(color), width=width)
    shape.commit()
    return 1


def _arrow_head(a: pymupdf.Point, b: pymupdf.Point, size: float = 10.0):
    import math
    ang = math.atan2(b.y - a.y, b.x - a.x)
    left = (b.x - size * math.cos(ang - 0.45), b.y - size * math.sin(ang - 0.45))
    right = (b.x - size * math.cos(ang + 0.45), b.y - size * math.sin(ang + 0.45))
    return [b, pymupdf.Point(*left), pymupdf.Point(*right), b]


def add_image_stamp(page, rect: Sequence[float], image_bytes: bytes, *,
                    opacity: float = 1.0) -> int:
    """Place an image (signature scan, logo) inside ``rect``."""
    page.insert_image(pymupdf.Rect(*rect), stream=image_bytes, overlay=True,
                      keep_proportion=True, opacity=float(opacity))
    return 1


# ------------------------------------------------------------------ listing

_ANNOTS = {
    "Highlight": "highlight", "Underline": "underline", "StrikeOut": "strikethrough",
    "Squiggly": "squiggly", "Text": "note", "FreeText": "freetext",
    "Stamp": "stamp", "Square": "rectangle", "Circle": "circle",
    "Line": "line", "Polygon": "polygon", "PolyLine": "polyline",
    "Ink": "ink", "Caret": "caret", "FileAttachment": "attachment",
    "Redact": "redact", "Widget": "widget", "Link": "link",
}


def list_annots(page) -> list[AnnotInfo]:
    out: list[AnnotInfo] = []
    for i, annot in enumerate(page.annots() or []):
        try:
            info = annot.info or {}
        except Exception:  # pragma: no cover - defensive
            info = {}
        colors = None
        try:
            c = annot.colors
            colors = tuple(c.get("stroke") or c.get("fill") or ()) or None
        except Exception:  # pragma: no cover - defensive
            colors = None
        out.append(AnnotInfo(
            index=i,
            type=_ANNOTS.get(annot.type[1], annot.type[1].lower()),
            rect=tuple(annot.rect),
            content=(info.get("content") or ""),
            author=(info.get("title") or ""),
            color=colors,
        ))
    return out


def delete_annot(page, index: int) -> bool:
    annots = list(page.annots() or [])
    if 0 <= index < len(annots):
        page.delete_annot(annots[index])
        return True
    return False


def update_note(page, index: int, content: str, author: str | None = None) -> bool:
    annots = list(page.annots() or [])
    if not (0 <= index < len(annots)):
        return False
    annot = annots[index]
    info = dict(annot.info or {})
    info["content"] = content
    if author is not None:
        info["title"] = author
    annot.set_info(info)
    annot.update()
    return True


def search_highlights(page, query: str, *, color="yellow", author: str = "",
                      limit: int = 500) -> int:
    """Highlight every occurrence of ``query`` on the page (search + mark)."""
    if not query:
        return 0
    rects = page.search_for(query, quads=False)
    if not rects:
        return 0
    return add_highlight(page, rects[:limit], color=color, author=author)
