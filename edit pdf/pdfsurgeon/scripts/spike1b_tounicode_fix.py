"""PHASE 0 SPIKE 1b: test whether rewriting the ToUnicode CMap from presentation
forms -> base letters fixes Arabic extraction (logical order).

If this works, PDFSurgeon post-processes fonts it writes so that
find/replace + text extraction work on Arabic.
"""
from __future__ import annotations
import re
import sys
import unicodedata
import warnings
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
warnings.filterwarnings("ignore")

import pymupdf

ROOT = Path(r"E:\edit pdf\pdfsurgeon")
FONTS = ROOT / "fonts"
OUT = Path(r"C:\Users\saladin\AppData\Local\Temp\opencode")

CSS = """
@font-face { font-family: 'Amiri'; src: url(Amiri-Regular.ttf); }
body { font-family: 'Amiri'; font-size: 20px; }
"""
ARABIC = "السَّلَامُ عَلَيْكُمْ وَرَحْمَةُ اللَّهِ"
MIXED = "Le rapport نُصْدِرَ في 2026 بـ 123 صفحة"


def decompose(cp: int) -> str:
    """Map a codepoint to its canonical/base form (presentation form -> letter)."""
    ch = chr(cp)
    # NFKC turns Arabic presentation forms into base letters (possibly 2 chars
    # for lam-alef ligatures).
    d = unicodedata.normalize("NFKC", ch)
    if d == ch and 0xFE70 <= cp <= 0xFEFC:
        # fall back to explicit table via decomposition mapping
        dec = unicodedata.decomposition(ch)
        if dec:
            parts = dec.split()
            if parts and parts[0].startswith("<"):
                parts = parts[1:]
            d = "".join(chr(int(p, 16)) for p in parts)
    return d


def parse_tounicode(data: str) -> dict[int, str]:
    """Parse bfchar/bfrange entries into {codepoint: unicode string}."""
    mapping: dict[int, str] = {}

    def hexstr(s: str) -> str:
        s = s.strip()
        if len(s) % 4:
            s = s.zfill(len(s) + (4 - len(s) % 4))
        return "".join(chr(int(s[i:i + 4], 16)) for i in range(0, len(s), 4))

    for m in re.finditer(r"beginbfchar(.*?)endbfchar", data, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", m.group(1)):
            mapping[int(src, 16)] = hexstr(dst)

    for m in re.finditer(r"beginbfrange(.*?)endbfrange", data, re.S):
        body = m.group(1)
        # form: <lo> <hi> <dst>   or   <lo> <hi> [<d1> <d2> ...]
        for lo_s, hi_s, dst_s in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", body
        ):
            lo, hi = int(lo_s, 16), int(hi_s, 16)
            base = int(dst_s, 16)
            width = len(dst_s) - (len(dst_s) % 4) or 4
            for i in range(hi - lo + 1):
                mapping[lo + i] = chr(base + i)
        for lo_s, hi_s, arr in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", body, re.S
        ):
            lo, hi = int(lo_s, 16), int(hi_s, 16)
            items = re.findall(r"<([0-9A-Fa-f]+)>", arr)
            for i, it in enumerate(items[: hi - lo + 1]):
                mapping[lo + i] = hexstr(it)
    return mapping


def render_tounicode(mapping: dict[int, str]) -> str:
    """Serialize {code: str} back into a ToUnicode CMap (bfchar only)."""
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    codes = sorted(mapping)
    for i in range(0, len(codes), 100):
        chunk = codes[i:i + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for c in chunk:
            dst = "".join(f"{ord(ch):04X}" for ch in mapping[c])
            lines.append(f"<{c:04X}> <{dst}>")
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(lines)


def fix_tounicode(doc: pymupdf.Document) -> int:
    """Rewrite every font ToUnicode: presentation forms -> base letters."""
    fixed = 0
    for xref in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(xref, compressed=True)
        except Exception:
            continue
        m = re.search(r"/ToUnicode\s+(\d+)\s+\d+\s+R", obj)
        if not m:
            continue
        tux = int(m.group(1))
        try:
            data = doc.xref_stream(tux).decode("latin-1")
        except Exception:
            continue
        mapping = parse_tounicode(data)
        if not mapping:
            continue
        new_map: dict[int, str] = {}
        changed = False
        for code, s in mapping.items():
            out = "".join(decompose(ord(ch)) for ch in s)
            if out != s:
                changed = True
            new_map[code] = out
        if not changed:
            continue
        new_stream = render_tounicode(new_map).encode("latin-1")
        doc.update_stream(tux, new_stream, compress=True)
        fixed += 1
    return fixed


def main() -> int:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_htmlbox(
        pymupdf.Rect(50, 60, 545, 200),
        f"<p>{ARABIC}</p><p>{MIXED}</p>",
        css=CSS,
        archive=pymupdf.Archive(str(FONTS)),
    )

    print("BEFORE:")
    print(" ", repr(page.get_text("text")))

    n = fix_tounicode(doc)
    print(f"\nfixed {n} ToUnicode stream(s)")

    # re-open to force re-parse
    tmp = OUT / "tounicode_fixed.pdf"
    doc.save(str(tmp))
    doc.close()

    doc2 = pymupdf.open(str(tmp))
    page2 = doc2[0]
    after = page2.get_text("text")
    print("AFTER:")
    print(" ", repr(after))

    failures = []
    if ARABIC.split()[0] not in after:
        failures.append("Arabic base letters not found after fix")
    if "نُصْدِرَ" not in after:
        failures.append("mixed-line Arabic not found after fix")
    if "Le rapport" not in after:
        failures.append("Latin lost")

    # logical order check: in logical order the Arabic word appears as typed
    print("\nsearch_for:", page2.search_for("عَلَيْكُمْ"))
    print("search_for mixed:", page2.search_for("صفحة"))

    print("\nRESULT:", "PASS" if not failures else "FAIL")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
