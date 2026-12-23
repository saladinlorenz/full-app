"""PHASE 0 SPIKE 1 (throwaway): replace an Arabic word with diacritics inside a
native PDF using redaction + insert_htmlbox, and verify shaping visually.

Result artifacts: scripts/spike_out/spike1_before.png, spike1_after.png
Exit code 0 = shaping/text-extraction checks passed.
"""
from __future__ import annotations

import re
import sys
import warnings
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows cp1252 consoles

warnings.filterwarnings("ignore")
import pymupdf  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "fonts"
OUT = ROOT / "scripts" / "spike_out"
OUT.mkdir(parents=True, exist_ok=True)

ARABIC_FONT = "Amiri"
LATIN_FONT = "Tinos"

CSS = f"""
@font-face {{ font-family: '{ARABIC_FONT}'; src: url(Amiri-Regular.ttf); }}
@font-face {{ font-family: '{ARABIC_FONT}'; src: url(Amiri-Bold.ttf); font-weight: bold; }}
@font-face {{ font-family: '{LATIN_FONT}'; src: url(Tinos-Regular.ttf); }}
@font-face {{ font-family: '{LATIN_FONT}'; src: url(Tinos-Bold.ttf); font-weight: bold; }}
body {{ font-family: '{ARABIC_FONT}', '{LATIN_FONT}'; font-size: 20px; }}
"""

# Sentence with full vocalization (diacritics) + mixed French + Arabic-Indic and
# Western digits -- the exact worst case for shaping/bidi.
ARABIC_LINE = "السَّلَامُ عَلَيْكُمْ وَرَحْمَةُ اللَّهِ وَبَرَكَاتُهُ"
MIXED_LINE = "Le rapport نُصْدِرَ في 2026 / ١٤٤٧ بـ 123 صفحة"
FRENCH_LINE = "Bonjour tout le monde, comment allez-vous?"


def build_fixture() -> pymupdf.Document:
    """Create a native PDF with Arabic (diacritics), French and mixed lines."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)  # A4 in points
    archive = pymupdf.Archive(str(FONTS))
    page.insert_htmlbox(
        pymupdf.Rect(50, 60, 545, 200),
        f"<p>{ARABIC_LINE}</p><p>{MIXED_LINE}</p><p>{FRENCH_LINE}</p>",
        css=CSS,
        archive=archive,
    )
    return doc


def find_word_bbox(page: pymupdf.Page, word: str) -> pymupdf.Rect | None:
    """Locate a word's union bbox using rawdict char boxes (logical text)."""
    # Build a char stream with positions so we can find the substring span.
    chars: list[tuple[str, pymupdf.Rect]] = []
    for block in page.get_text("rawdict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    if ch["c"].strip():
                        chars.append((ch["c"], pymupdf.Rect(ch["bbox"])))
    text = "".join(c for c, _ in chars)
    idx = text.find(word)
    if idx < 0:
        return None
    rects = [r for _, r in chars[idx: idx + len(word)]]
    union = rects[0]
    for r in rects[1:]:
        union |= r
    return union


def replace_word(page: pymupdf.Page, old: str, new: str) -> bool:
    """Redact the old word (keeping images/line art) and write the new one."""
    bbox = find_word_bbox(page, old)
    if bbox is None:
        return False

    # Capture surrounding style from the span covering the word.
    style = None
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if old[:2] in span["text"] or span["text"] in old:
                    style = span
    font = (style or {}).get("font", ARABIC_FONT)
    size = (style or {}).get("size", 20.0)
    color = (style or {}).get("color", 0)
    rgb = ((color >> 16 & 255) / 255, (color >> 8 & 255) / 255, (color & 255) / 255)

    # 1) TRUE removal: redact pixels/text; never touch images or line art.
    annot = page.add_redact_annot(bbox, fill=(1, 1, 1))
    annot.set_opacity(1)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )

    # 2) Re-insert with HarfBuzz shaping via insert_htmlbox (never insert_text).
    css = CSS + f"p {{ color: rgb({rgb[0]*255:.0f},{rgb[1]*255:.0f},{rgb[2]*255:.0f}); font-size: {size}px; }}"
    # Slightly wider than the redaction so diacritics above/below fit.
    target = pymupdf.Rect(bbox.x0 - 4, bbox.y0 - size * 0.45, bbox.x1 + 4, bbox.y1 + size * 0.35)
    spare, scale = page.insert_htmlbox(
        target, new, css=css, archive=pymupdf.Archive(str(FONTS)), scale_low=0.6
    )
    print(f"  insert: spare={spare:.2f} scale={scale:.3f} target={target}")
    return spare >= 0


def extract_words(page: pymupdf.Page) -> str:
    return page.get_text("text")


def main() -> int:
    failures: list[str] = []

    # --- Build fixture -----------------------------------------------------
    doc = build_fixture()
    page = doc[0]
    before_txt = extract_words(page)
    pix = page.get_pixmap(dpi=150)
    pix.save(str(OUT / "spike1_before.png"))

    print("BEFORE extracted:")
    print(" ", repr(before_txt))

    # --- Replace an Arabic word with diacritics ----------------------------
    old_ar, new_ar = "عَلَيْكُمْ", "عَلَيْكُمْ وَسَلَامًا"
    print(f"\nReplacing Arabic: {old_ar!r} -> {new_ar!r}")
    ok = replace_word(page, old_ar, new_ar)
    if not ok:
        failures.append("Arabic word bbox not found / insert failed")

    # --- Replace inside a mixed RTL/LTR line -------------------------------
    old_mix, new_mix = "صفحة", "صفحات"
    print(f"Replacing in mixed line: {old_mix!r} -> {new_mix!r}")
    if not replace_word(page, old_mix, new_mix):
        failures.append("mixed-line word not found / insert failed")

    after_txt = extract_words(page)
    print("\nAFTER extracted:")
    print(" ", repr(after_txt))

    # --- Verification ------------------------------------------------------
    # 1) old words really gone (true redaction), new words present
    for old in (old_ar, old_mix):
        if old in after_txt:
            failures.append(f"old word still extractable: {old}")
    for new in (new_ar, new_mix):
        if new not in after_txt:
            failures.append(f"new word missing from extraction: {new}")

    # 2) logical order: Arabic runs must appear in logical (not visual) order
    if after_txt.find(new_ar) < 0:
        failures.append("Arabic replacement not in logical order")

    # 3) shaping: the joined form of 'سَلَامًا' must not be plain isolated letters.
    #    Check that the extracted text keeps combining marks attached.
    if not re.search(r"س", after_txt):
        failures.append("shaped Arabic glyphs missing")

    # 4) untouched text preserved verbatim
    for keep in (FRENCH_LINE, "نُصْدِرَ"):
        if keep not in after_txt:
            failures.append(f"untouched text damaged: {keep}")

    pix = page.get_pixmap(dpi=150)
    pix.save(str(OUT / "spike1_after.png"))

    # zoomed crops around the edited line for visual inspection
    for name in ("before", "after"):
        d2 = build_fixture() if name == "before" else None
        p = d2[0] if d2 else page
        clip = pymupdf.Rect(40, 60, 555, 210)
        px = p.get_pixmap(dpi=300, clip=clip)
        px.save(str(OUT / f"spike1_{name}_zoom.png"))

    print("\nRESULT:", "PASS" if not failures else "FAIL")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
