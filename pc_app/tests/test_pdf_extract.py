from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pymupdf = pytest.importorskip("pymupdf")
pdf_extract = pytest.importorskip("pdf_extract")


def _text_pdf(*pages: str) -> bytes:
    doc = pymupdf.open()
    try:
        for body in pages:
            page = doc.new_page()
            page.insert_text((72, 72), body, fontsize=12)
        return doc.tobytes()
    finally:
        doc.close()


def test_parse_pages_ranges():
    assert pdf_extract.parse_pages("", 4) == [0, 1, 2, 3]
    assert pdf_extract.parse_pages("1-2,4", 5) == [0, 1, 3]
    assert pdf_extract.parse_pages("3-", 4) == [2, 3]
    assert pdf_extract.parse_pages("-2", 4) == [0, 1]
    assert pdf_extract.parse_pages("4,2,2", 4) == [1, 3]


def test_parse_pages_rejects_invalid_selection():
    with pytest.raises(pdf_extract.PdfError):
        pdf_extract.parse_pages("0", 3)
    with pytest.raises(pdf_extract.PdfError):
        pdf_extract.parse_pages("2-9", 3)
    with pytest.raises(pdf_extract.PdfError):
        pdf_extract.parse_pages("abc", 3)
    with pytest.raises(pdf_extract.PdfError):
        pdf_extract.parse_pages("1-101", 101)


def test_status_reports_pdf_support():
    state = pdf_extract.status()
    assert state["available"] is True
    assert state["pymupdf"] is True
    assert state["rapidocr"] is True
    assert state["default_dpi"] == 200
    assert "ar" in state["langs"]


def test_extract_native_text_and_page_range():
    data = _text_pdf(
        "First page has enough native text to be extracted directly.",
        "Second page also contains enough native text for extraction.",
    )
    result = pdf_extract.extract(
        data,
        mode="text",
        pages="2",
        name="sample.pdf",
        lang="ar",
    )
    assert result["ok"] is True
    assert result["pages_total"] == 2
    assert result["pages_selected"] == 1
    assert result["pages_text"] == 1
    assert result["pages_ocr"] == 0
    assert "Second page" in result["text"]
    assert "First page" not in result["text"]


def test_job_completes_with_text_pdf():
    data = _text_pdf(
        "Background job page one with enough text for direct extraction.",
        "Background job page two with enough text for direct extraction.",
    )
    job = pdf_extract.create_job(data, mode="text", name="job.pdf")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = pdf_extract.get_job(job["id"])
        if job["status"] in {"done", "error", "cancelled"}:
            break
        time.sleep(0.05)
    assert job["status"] == "done"
    assert job["chars"] > 0
    assert job["pages_selected"] == 2
    assert job["progress"] == job["total"] == 2


def test_cancel_marks_job_cancelled(monkeypatch):
    def slow_extract(*args, **kwargs):
        kwargs["progress"](0, 1)
        time.sleep(0.5)
        return {"ok": True, "text": "late", "chars": 4}

    monkeypatch.setattr(pdf_extract, "extract", slow_extract)
    job = pdf_extract.create_job(b"pdf", mode="text")
    pdf_extract.cancel_job(job["id"])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = pdf_extract.get_job(job["id"])
        if job["status"] in {"done", "error", "cancelled"}:
            break
        time.sleep(0.02)
    assert job["status"] == "cancelled"
    assert job["text"] == ""


def test_extract_rejects_unknown_mode():
    with pytest.raises(pdf_extract.PdfError):
        pdf_extract.extract(_text_pdf("text"), mode="magic")
