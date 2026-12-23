"""AcroForm support: enumerate fields, fill text/checkbox/radio values, and
create simple text fields on a page.

Values are written through PyMuPDF widgets and flushed with ``widget.update()``,
which regenerates the field appearance so filled forms print correctly.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Sequence

import pymupdf

logger = logging.getLogger(__name__)

_FIELD_TYPES = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text",
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "listbox",
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
    pymupdf.PDF_WIDGET_TYPE_BUTTON: "button",
    pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
}


@dataclass
class FieldInfo:
    page: int
    name: str
    type: str
    value: Any
    rect: tuple[float, float, float, float]
    choices: list[str] | None = None
    read_only: bool = False


def list_fields(doc) -> list[FieldInfo]:
    out: list[FieldInfo] = []
    for pno, page in enumerate(doc):
        for widget in page.widgets() or []:
            try:
                wtype = _FIELD_TYPES.get(widget.field_type, "unknown")
            except Exception:  # pragma: no cover - defensive
                wtype = "unknown"
            choices = None
            if wtype in ("listbox", "combobox"):
                try:
                    choices = list(widget.choice_values or [])
                except Exception:  # pragma: no cover - defensive
                    choices = None
            out.append(FieldInfo(
                page=pno,
                name=widget.field_name or f"_unnamed_{pno}_{len(out)}",
                type=wtype,
                value=widget.field_value,
                rect=tuple(widget.rect),
                choices=choices,
                read_only=bool(widget.field_flags & 1 << 0) if widget.field_flags else False,
            ))
    return out


def _find_widget(doc, name: str, page: int | None = None):
    pages = [page] if page is not None else range(doc.page_count)
    for pno in pages:
        page_obj = doc.load_page(int(pno))
        for widget in page_obj.widgets() or []:
            if (widget.field_name or "") == name:
                return page_obj, widget
    return None, None


def fill_field(doc, name: str, value: Any, page: int | None = None) -> bool:
    """Set a field value (str for text, bool for checkboxes)."""
    page_obj, widget = _find_widget(doc, name, page)
    if widget is None:
        return False
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        widget.field_value = bool(value) if not isinstance(value, str) else value.lower() in (
            "1", "true", "yes", "on",
        )
    elif widget.field_type == pymupdf.PDF_WIDGET_TYPE_LISTBOX:
        widget.field_value = value
    else:
        widget.field_value = "" if value is None else str(value)
    widget.update()
    return True


def fill_fields(doc, values: dict[str, Any]) -> dict[str, bool]:
    """Fill many fields at once; returns {name: applied}."""
    return {name: fill_field(doc, name, value) for name, value in values.items()}


def clear_field(doc, name: str, page: int | None = None) -> bool:
    page_obj, widget = _find_widget(doc, name, page)
    if widget is None:
        return False
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        widget.field_value = False
    else:
        widget.field_value = ""
    widget.update()
    return True


def set_field_flags(doc, name: str, *, read_only: bool | None = None,
                    required: bool | None = None, page: int | None = None) -> bool:
    page_obj, widget = _find_widget(doc, name, page)
    if widget is None:
        return False
    flags = int(widget.field_flags or 0)
    if read_only is not None:
        flags = (flags | 1) if read_only else (flags & ~1)
    if required is not None:
        flags = (flags | 2) if required else (flags & ~2)
    widget.field_flags = flags
    widget.update()
    return True


def _make_widget(rect: Sequence[float], field_type: int, name: str,
                 *, value: Any = None, fontsize: float = 11.0,
                 fontname: str = "helv") -> pymupdf.Widget:
    w = pymupdf.Widget()
    w.rect = pymupdf.Rect(*rect)
    w.field_type = field_type
    w.field_name = name
    if value is not None:
        w.field_value = value
    w.text_fontsize = float(fontsize)
    if fontname:
        w.text_font = fontname
    return w


def add_text_field(page, rect: Sequence[float], name: str, value: str = "",
                   *, fontsize: float = 11.0, fontname: str = "helv",
                   align: int = 0) -> str:
    """Create a text field on ``page``; returns the field name."""
    r = pymupdf.Rect(*rect)
    if r.width < 8 or r.height < 8:
        raise ValueError("Field rectangle is too small")
    w = _make_widget(rect, pymupdf.PDF_WIDGET_TYPE_TEXT, name,
                     value=value, fontsize=fontsize, fontname=fontname)
    w.text_align = int(align)
    page.add_widget(w)
    return name


def add_checkbox(page, rect: Sequence[float], name: str, value: bool = False,
                 *, fontsize: float = 11.0) -> str:
    r = pymupdf.Rect(*rect)
    if r.width < 8 or r.height < 8:
        raise ValueError("Field rectangle is too small")
    w = _make_widget(rect, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, name,
                     value=bool(value), fontsize=fontsize)
    page.add_widget(w)
    return name


def add_choice(page, rect: Sequence[float], name: str, choices: Sequence[str],
               *, value: str | None = None, combo: bool = True,
               fontsize: float = 11.0) -> str:
    r = pymupdf.Rect(*rect)
    if r.width < 8 or r.height < 8:
        raise ValueError("Field rectangle is too small")
    w = _make_widget(
        rect,
        pymupdf.PDF_WIDGET_TYPE_COMBOBOX if combo else pymupdf.PDF_WIDGET_TYPE_LISTBOX,
        name,
        value=value if value is not None else (choices[0] if choices else ""),
        fontsize=fontsize,
    )
    try:
        w.choice_values = list(choices)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Could not set choices for %s: %s", name, exc)
    page.add_widget(w)
    return name


def delete_field(doc, name: str) -> bool:
    page_obj, widget = _find_widget(doc, name)
    if widget is None:
        return False
    page_obj.delete_widget(widget)
    return True


def fields_payload(doc) -> list[dict]:
    """JSON-friendly view for the UI."""
    return [
        {
            "page": f.page, "name": f.name, "type": f.type,
            "value": f.value if not isinstance(f.value, bytes) else "",
            "rect": [round(v, 2) for v in f.rect],
            "choices": f.choices, "read_only": f.read_only,
        }
        for f in list_fields(doc)
    ]
