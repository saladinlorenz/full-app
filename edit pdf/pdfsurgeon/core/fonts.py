"""Font registry, matching, fallback chains, and ToUnicode repair.

PDFSurgeon bundles OFL fonts and picks the closest match for a span being
edited.  It also repairs the ``ToUnicode`` CMap of fonts it writes, because
MuPDF's HTML writer only maps glyphs that carry a ``cmap`` entry in the source
font.  Arabic contextual forms produced through GSUB (named ``glyph01843`` and
friends in Amiri) have no such entry, so extractors read glyph ids as Unicode
and produce Telugu/Syriac junk.  We rebuild a complete ``GID -> Unicode`` map
by shaping probe strings with HarfBuzz, which restores searchable,
logical-order Arabic.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

logger = logging.getLogger(__name__)

FONTS_DIR = Path(__file__).resolve().parents[1] / "fonts"

# Static instances generated on demand from the bundled variable fonts.
CACHE_DIR = FONTS_DIR / "_static"

# Ordered fallback chain per script.  The first entry that covers every
# requested codepoint wins; otherwise the first entry is used as a last resort.
SCRIPT_FONTS: dict[str, tuple[str, ...]] = {
    "arabic": (
        "Amiri",
        "NotoNaskhArabic",
        "ScheherazadeNew",
        "NotoSansArabic",
        "Cairo",
    ),
    "latin": (
        "Tinos",
        "Arimo",
        "NotoSans",
        "NotoSerif",
        "Cousine",
    ),
    "mono": ("Cousine", "NotoSans", "Tinos"),
}

# Families declared in CSS by their family name -> file stem(s) per weight/style.
# Order matters: it defines the CSS font-family stack handed to MuPDF.
FONT_FILES: dict[str, dict[tuple[int, str], str]] = {
    "Amiri": {(400, "normal"): "Amiri-Regular", (700, "normal"): "Amiri-Bold",
              (400, "italic"): "Amiri-Italic", (700, "italic"): "Amiri-BoldItalic"},
    "NotoNaskhArabic": {(400, "normal"): "NotoNaskhArabic-Regular",
                        (700, "normal"): "NotoNaskhArabic-Bold"},
    "ScheherazadeNew": {(400, "normal"): "ScheherazadeNew-Regular",
                        (700, "normal"): "ScheherazadeNew-Bold"},
    "NotoSansArabic": {(400, "normal"): "NotoSansArabic-Regular",
                       (700, "normal"): "NotoSansArabic-Bold"},
    "Cairo": {(400, "normal"): "Cairo-Regular", (700, "normal"): "Cairo-Bold",
              (400, "italic"): "Cairo-Italic", (700, "italic"): "Cairo-BoldItalic"},
    # Metric-compatible clones of Arial / Times / Courier (OFL).
    "Tinos": {(400, "normal"): "Tinos-Regular", (700, "normal"): "Tinos-Bold",
              (400, "italic"): "Tinos-Italic", (700, "italic"): "Tinos-BoldItalic"},
    "Arimo": {(400, "normal"): "Arimo-Regular", (700, "normal"): "Arimo-Bold",
              (400, "italic"): "Arimo-Italic", (700, "italic"): "Arimo-BoldItalic"},
    "Cousine": {(400, "normal"): "Cousine-Regular", (700, "normal"): "Cousine-Bold",
                (400, "italic"): "Cousine-Italic", (700, "italic"): "Cousine-BoldItalic"},
    "NotoSans": {(400, "normal"): "NotoSans-Regular", (700, "normal"): "NotoSans-Bold",
                 (400, "italic"): "NotoSans-Italic", (700, "italic"): "NotoSans-BoldItalic"},
    "NotoSerif": {(400, "normal"): "NotoSerif-Regular", (700, "normal"): "NotoSerif-Bold",
                  (400, "italic"): "NotoSerif-Italic", (700, "italic"): "NotoSerif-BoldItalic"},
}

# Variable-font sources -> (axis settings per weight/style) used to mint statics.
_VF_SOURCES: dict[str, tuple[str, dict[tuple[int, str], dict[str, float]]]] = {
    "NotoNaskhArabic": ("NotoNaskhArabic-VF.ttf",
                        {(400, "normal"): {"wght": 400}, (700, "normal"): {"wght": 700}}),
    "NotoSansArabic": ("NotoSansArabic-VF.ttf",
                       {(400, "normal"): {"wght": 400, "wdth": 100},
                        (700, "normal"): {"wght": 700, "wdth": 100}}),
    "Cairo": ("Cairo-VF.ttf",
              {(400, "normal"): {"wght": 400, "slnt": 0},
               (700, "normal"): {"wght": 700, "slnt": 0},
               (400, "italic"): {"wght": 400, "slnt": -6},
               (700, "italic"): {"wght": 700, "slnt": -6}}),
    "Arimo": ("Arimo-VF.ttf",
              {(400, "normal"): {"wght": 400}, (700, "normal"): {"wght": 700}}),
    "NotoSans": ("NotoSans-VF.ttf",
                 {(400, "normal"): {"wght": 400, "wdth": 100},
                  (700, "normal"): {"wght": 700, "wdth": 100}}),
    "NotoSerif": ("NotoSerif-VF.ttf",
                  {(400, "normal"): {"wght": 400, "wdth": 100},
                   (700, "normal"): {"wght": 700, "wdth": 100}}),
}

# Italic variable sources are separate files.
_VF_ITALIC_SOURCES: dict[str, tuple[str, dict[tuple[int, str], dict[str, float]]]] = {
    "Arimo": ("Arimo-Italic-VF.ttf",
              {(400, "italic"): {"wght": 400}, (700, "italic"): {"wght": 700}}),
    "NotoSans": ("NotoSans-Italic-VF.ttf",
                 {(400, "italic"): {"wght": 400, "wdth": 100},
                  (700, "italic"): {"wght": 700, "wdth": 100}}),
    "NotoSerif": ("NotoSerif-Italic-VF.ttf",
                  {(400, "italic"): {"wght": 400, "wdth": 100},
                   (700, "italic"): {"wght": 700, "wdth": 100}}),
}


@dataclass(frozen=True)
class FontFace:
    """A concrete, usable font file with its style attributes."""

    family: str
    path: Path
    weight: int = 400
    style: str = "normal"
    script: str = "latin"
    serif: bool = False
    units_per_em: int = 1000
    avg_width: float = 0.5
    glyph_names: frozenset[str] = field(default_factory=frozenset)

    @property
    def css_family(self) -> str:
        return self.family

    @property
    def bold(self) -> bool:
        return self.weight >= 600

    @property
    def italic(self) -> bool:
        return self.style == "italic"


@dataclass(frozen=True)
class FontMatch:
    """The outcome of matching a required style against the registry."""

    face: FontFace
    score: float
    reason: str
    missing_codepoints: tuple[int, ...] = ()


class FontRegistry:
    """Discovers bundled fonts, instances variable fonts, and matches styles."""

    def __init__(self, fonts_dir: Path | None = None) -> None:
        self.fonts_dir = Path(fonts_dir) if fonts_dir else FONTS_DIR
        self.cache_dir = self.fonts_dir / "_static"
        self._faces: list[FontFace] = []
        self._by_family: dict[str, dict[tuple[int, str], FontFace]] = {}
        self._coverage: dict[Path, set[int]] = {}
        self._gid_cache: dict[Path, dict[int, str]] = {}
        self._loaded = False

    # ------------------------------------------------------------------ setup

    def load(self) -> None:
        """Materialise static fonts and index every face."""
        if self._loaded:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        for family, styles in FONT_FILES.items():
            for (weight, style), stem in styles.items():
                path = self._resolve(family, stem, weight, style)
                if path is None:
                    continue
                face = self._describe(family, path, weight, style)
                self._faces.append(face)
                self._by_family.setdefault(family, {})[(weight, style)] = face
        self._loaded = True
        logger.info("FontRegistry: indexed %d faces from %s", len(self._faces), self.fonts_dir)

    def _resolve(self, family: str, stem: str, weight: int, style: str) -> Path | None:
        """Return the on-disk path for a face, minting a static instance if needed."""
        direct = self.fonts_dir / f"{stem}.ttf"
        if direct.exists():
            return direct

        # Mint from a variable font.
        for source_table in (_VF_SOURCES, _VF_ITALIC_SOURCES):
            if family not in source_table:
                continue
            src_name, variants = source_table[family]
            if (weight, style) not in variants:
                continue
            src = self.fonts_dir / src_name
            if not src.exists():
                continue
            out = self.cache_dir / f"{stem}.ttf"
            if not out.exists():
                try:
                    self._instance(src, out, variants[(weight, style)])
                except Exception as exc:  # pragma: no cover - defensive
                    logger.error("Failed to instance %s -> %s: %s", src_name, out, exc)
                    continue
            return out
        return None

    @staticmethod
    def _instance(src: Path, dst: Path, loc: dict[str, float]) -> None:
        from fontTools import varLib
        from fontTools.ttLib import TTFont

        font = TTFont(str(src))
        if hasattr(varLib, "instancer"):
            varLib.instancer.instantiateVariableFont(font, loc, inplace=True)
        else:  # pragma: no cover - older fonttools
            from fontTools.varLib import instancer
            instancer.instantiateVariableFont(font, loc, inplace=True)
        font.save(str(dst))
        font.close()

    def _describe(self, family: str, path: Path, weight: int, style: str) -> FontFace:
        from fontTools.ttLib import TTFont

        upem, avg, names, serif = 1000, 0.5, frozenset(), False
        try:
            font = TTFont(str(path), lazy=True)
            upem = font["head"].unitsPerEm
            cmap = font.getBestCmap() or {}
            names = frozenset(cmap.keys())
            hmtx = font.get("hmtx")
            if hmtx and cmap:
                widths = [hmtx[glyph][0] for glyph in hmtx.metrics.values()][:512]
                if widths:
                    avg = (sum(widths) / len(widths)) / upem
            os2 = font.get("OS/2")
            if os2 is not None:
                serif = bool(getattr(os2, "panose", None) and os2.panose.bFamilyType in (2, 3))
            font.close()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not read metrics for %s: %s", path.name, exc)

        script = "arabic" if family in SCRIPT_FONTS["arabic"] else "latin"
        return FontFace(
            family=family, path=path, weight=weight, style=style, script=script,
            serif=serif, units_per_em=upem, avg_width=avg, glyph_names=names,
        )

    # -------------------------------------------------------------- accessors

    @property
    def faces(self) -> list[FontFace]:
        self.load()
        return list(self._faces)

    def families(self) -> list[str]:
        self.load()
        return list(FONT_FILES.keys())

    def get(self, family: str, weight: int = 400, style: str = "normal") -> FontFace | None:
        self.load()
        table = self._by_family.get(family)
        if not table:
            return None
        if (weight, style) in table:
            return table[(weight, style)]
        # Fall back along weight then style.
        want_bold = weight >= 600
        for (w, s), face in table.items():
            if (w >= 600) == want_bold and s == style:
                return face
        for (w, s), face in table.items():
            if (w >= 600) == want_bold:
                return face
        return next(iter(table.values()))

    def covers(self, face: FontFace, codepoints: Iterable[int]) -> set[int]:
        """Return the subset of ``codepoints`` the face cannot render."""
        self.load()
        cov = self._coverage.get(face.path)
        if cov is None:
            try:
                from fontTools.ttLib import TTFont

                font = TTFont(str(face.path), lazy=True)
                cov = set((font.getBestCmap() or {}).keys())
                font.close()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Coverage read failed for %s: %s", face.path.name, exc)
                cov = set()
            self._coverage[face.path] = cov
        return {cp for cp in codepoints if cp and cp not in cov}

    # --------------------------------------------------------------- matching

    def match(
        self,
        family: str | None = None,
        weight: int = 400,
        style: str = "normal",
        script: str = "latin",
        codepoints: Sequence[int] = (),
        serif: bool | None = None,
    ) -> FontMatch:
        """Pick the best bundled face for a required style.

        Score combines family-name similarity, serif/sans agreement, weight and
        italic agreement, average-width closeness, and full glyph coverage.
        """
        self.load()
        codepoints = tuple(codepoints)
        best: FontMatch | None = None

        for face in self._faces:
            score = 0.0
            reasons: list[str] = []

            if family and face.family.lower() == family.lower():
                score += 50
                reasons.append("exact family")
            elif family:
                score += _name_similarity(family, face.family)

            if face.script == script:
                score += 12
                reasons.append("script")

            if (face.weight >= 600) == (weight >= 600):
                score += 8
                reasons.append("weight")
            score += max(0.0, 8.0 - abs(face.weight - weight) / 50.0)

            if face.italic == (style == "italic"):
                score += 6
                reasons.append("italic")

            if serif is not None:
                if face.serif == serif:
                    score += 5
                    reasons.append("serif")

            score += max(0.0, 6.0 - abs(face.avg_width - 0.5) * 4.0)

            missing = self.covers(face, codepoints)
            if codepoints and not missing:
                score += 25
                reasons.append("covers glyphs")
            elif missing:
                score -= 15 * min(len(missing), 10)

            candidate = FontMatch(
                face=face, score=score,
                reason=", ".join(reasons) or "fallback",
                missing_codepoints=tuple(missing),
            )
            if best is None or candidate.score > best.score:
                best = candidate

        if best is None:  # pragma: no cover - registry always has faces
            raise RuntimeError("No fonts indexed; check the fonts/ directory")
        return best

    def chain_for(self, script: str) -> tuple[str, ...]:
        return SCRIPT_FONTS.get(script, SCRIPT_FONTS["latin"])

    # -------------------------------------------------------------------- CSS

    def css(self, faces: Sequence[FontFace] | None = None, font_size: float = 12.0) -> str:
        """Build the CSS block (with ``@font-face`` rules) for ``insert_htmlbox``."""
        self.load()
        selected = list(faces) if faces else self._faces
        rules: list[str] = []
        families: list[str] = []
        for face in selected:
            url = face.path.name
            rules.append(
                "@font-face {"
                f" font-family: '{face.family}';"
                f" src: url({url});"
                f" font-weight: {face.weight};"
                f" font-style: {face.style};"
                "}"
            )
            if face.family not in families:
                families.append(face.family)
        stack = ", ".join(f"'{f}'" for f in families) or "'sans-serif'"
        rules.append(f"body, p, div, span {{ font-family: {stack}; font-size: {font_size}px; }}")
        return "\n".join(rules)

    def css_for_text(
        self,
        text: str,
        family: str | None = None,
        weight: int = 400,
        style: str = "normal",
        font_size: float = 12.0,
    ) -> tuple[str, FontMatch]:
        """CSS covering every script occurring in ``text``, plus the primary match."""
        self.load()
        scripts = detect_scripts(text)
        faces: list[FontFace] = []
        primary_script = scripts[0] if scripts else "latin"
        # Only score the primary face on glyphs of its own script: otherwise a
        # French line containing a couple of Arabic words would penalise every
        # Latin face for "missing" Arabic and pick an Arabic family for all of it.
        primary_cps = [ord(c) for c in text if script_of_char(c) == primary_script]
        primary = self.match(
            family=family, weight=weight, style=style,
            script=primary_script, codepoints=primary_cps,
        )
        faces.append(primary.face)
        for script in scripts[1:]:
            alt_cps = [ord(c) for c in text if script_of_char(c) == script]
            alt = self.match(script=script, weight=weight, style=style,
                             codepoints=alt_cps)
            if alt.face.path != primary.face.path:
                faces.append(alt.face)
        return self.css(faces, font_size), primary


# ---------------------------------------------------------------------- utils

def script_of_char(ch: str) -> str | None:
    """Return ``"arabic"`` / ``"latin"`` for ``ch``, or None if it is ignorable."""
    cp = ord(ch)
    if 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F or 0x08A0 <= cp <= 0x08FF \
            or 0xFB50 <= cp <= 0xFDFF or 0xFE70 <= cp <= 0xFEFF:
        return "arabic"
    if ch.isprintable() and not ch.isspace():
        return "latin"
    return None


def detect_scripts(text: str) -> list[str]:
    """Return the scripts present in ``text``, most frequent first."""
    counts: dict[str, int] = {}
    for ch in text:
        s = script_of_char(ch)
        if s:
            counts[s] = counts.get(s, 0) + 1
    if not counts:
        return ["latin"]
    return sorted(counts, key=counts.get, reverse=True)  # type: ignore[arg-type]


def _name_similarity(a: str, b: str) -> float:
    """Cheap token overlap score between two family names."""
    ta = set(re.split(r"[^a-z0-9]+", a.lower())) - {""}
    tb = set(re.split(r"[^a-z0-9]+", b.lower())) - {""}
    if not ta or not tb:
        return 0.0
    return 10.0 * len(ta & tb) / len(ta | tb)


def has_arabic(text: str) -> bool:
    return "arabic" in detect_scripts(text)


def to_base_arabic(text: str) -> str:
    """Normalise Arabic presentation forms and ligatures to base letters."""
    out = unicodedata.normalize("NFKC", text)
    return "".join(
        ch for ch in out
        if not (0xFE70 <= ord(ch) <= 0xFEFC and unicodedata.category(ch) == "So")
    ) or out


# ---------------------------------------------------------- ToUnicode repair

_ARABIC_LETTERS = (
    list(range(0x0621, 0x064B))
    + list(range(0x066E, 0x06D3))
    + [0x0640, 0x06D6, 0x06D7, 0x06E4, 0x06E5, 0x06E6]
)
_ARABIC_MARKS = list(range(0x064B, 0x065F)) + [0x0670, 0x0653, 0x0654, 0x0655]
_PROBE_CARRIERS = "بسلمنه"


def build_gid_map(font_path: Path | str, extra_texts: Sequence[str] = ()) -> dict[int, str]:
    """Derive a complete ``GID -> Unicode`` map for a font via HarfBuzz shaping.

    MuPDF can only reverse-map glyphs that appear in the font's ``cmap``.  Arabic
    contextual forms generated by GSUB do not, so we shape probe strings that put
    every letter in every joining position and record which glyph id came out.
    Glyphs that already carry a ``cmap`` entry keep that (preferred) mapping so
    base letters win over presentation forms.
    """
    font_path = Path(font_path)
    cache_key = (str(font_path), tuple(extra_texts))
    cached = FontRegistry._GLOBAL_GID_CACHE.get(cache_key)
    if cached is not None:
        return cached

    import uharfbuzz as hb
    from fontTools.ttLib import TTFont

    tt = TTFont(str(font_path), lazy=True)
    order = tt.getGlyphOrder()
    cmap = tt.getBestCmap() or {}
    tt.close()

    # Prefer base letters over presentation forms when a glyph has both.
    rev: dict[str, int] = {}
    for cp, gname in cmap.items():
        if gname not in rev or _prefer_base(cp, rev[gname]):
            rev[gname] = cp

    gid_map: dict[int, str] = {}
    for gid, gname in enumerate(order):
        cp = rev.get(gname)
        if cp is not None:
            gid_map[gid] = chr(cp)

    try:
        blob = hb.Blob.from_file_path(str(font_path))
        hb_font = hb.Font(hb.Face(blob))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("HarfBuzz unavailable for %s: %s", font_path.name, exc)
        FontRegistry._GLOBAL_GID_CACHE[cache_key] = gid_map
        return gid_map

    probes: list[str] = []
    letters = [chr(cp) for cp in _ARABIC_LETTERS if cp in cmap or True]
    for letter in letters:
        probes.append(letter)
        probes.append(letter + "ب")
        probes.append("ب" + letter)
        probes.append("ب" + letter + "ب")
    # Common ligatures / honoured forms.
    probes += ["لا", "الله", "بسم الله", "محمد", "السلام عليكم"]
    probes += list(extra_texts)

    for probe in probes:
        _record_probe(hb_font, probe, gid_map)

    FontRegistry._GLOBAL_GID_CACHE[cache_key] = gid_map
    return gid_map


def _prefer_base(new: int, old: int) -> bool:
    """True when ``new`` is a better (base-letter) mapping than ``old``."""
    def base_score(cp: int) -> int:
        if 0x0621 <= cp <= 0x064A or 0x066E <= cp <= 0x06D3:
            return 2
        if 0x064B <= cp <= 0x065F:
            return 1
        return 0
    return base_score(new) > base_score(old)


def _record_probe(hb_font, text: str, gid_map: dict[int, str]) -> None:
    """Shape ``text`` and map each unambiguously-clustered glyph to its substring."""
    import uharfbuzz as hb

    if not text:
        return
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    try:
        hb.shape(hb_font, buf)
    except Exception:  # pragma: no cover - defensive
        return
    infos = buf.glyph_infos
    if not infos:
        return

    # Cluster groups: glyphs sharing a cluster collectively cover one substring.
    groups: dict[int, list[int]] = {}
    for info in infos:
        groups.setdefault(info.cluster, []).append(info.codepoint)

    ordered = sorted(groups)
    for idx, cluster in enumerate(ordered):
        end = ordered[idx + 1] if idx + 1 < len(ordered) else len(text)
        if not (0 <= cluster < len(text)):
            continue
        substring = text[cluster:end]
        gids = groups[cluster]
        if len(gids) != 1 or not substring:
            continue  # ambiguous (base + mark) or empty: rely on cmap
        gid = gids[0]
        # Never let a probe overwrite a known base-letter mapping with junk.
        if gid not in gid_map or len(substring) > len(gid_map.get(gid, "")):
            gid_map[gid] = substring


def repair_tounicode(doc, font_xrefs: Iterable[int], extra_texts: Sequence[str] = ()) -> int:
    """Rewrite ``ToUnicode`` for the given font objects using HarfBuzz maps.

    Returns the number of streams rewritten.  Only fonts whose mapping we could
    derive are touched; everything else is left byte-identical.
    """
    import re as _re

    rewritten = 0
    for xref in font_xrefs:
        try:
            obj = doc.xref_object(xref, compressed=True)
        except Exception:  # pragma: no cover - defensive
            continue
        m = _re.search(r"/ToUnicode\s+(\d+)\s+\d+\s+R", obj)
        if not m:
            continue
        tux = int(m.group(1))
        base = _re.search(r"/BaseFont\s*/([^\s/>\]]+)", obj)
        if not base:
            continue
        font_path = _locate_font_file(base.group(1))
        if font_path is None:
            continue
        try:
            gid_map = build_gid_map(font_path, extra_texts)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("GID map failed for %s: %s", font_path.name, exc)
            continue
        if not gid_map:
            continue
        try:
            current = doc.xref_stream(tux).decode("latin-1")
        except Exception:  # pragma: no cover - defensive
            continue
        existing = _parse_tounicode(current)
        merged = dict(existing)
        changed = False
        for gid, s in gid_map.items():
            if gid in merged and _is_base(merged[gid]) and not _is_base(s):
                continue
            if merged.get(gid) != s:
                merged[gid] = s
                changed = True
        if not changed:
            continue
        try:
            doc.update_stream(tux, _render_tounicode(merged).encode("latin-1"), compress=True)
            rewritten += 1
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("ToUnicode rewrite failed for xref %d: %s", xref, exc)
    return rewritten


def _is_base(s: str) -> bool:
    return bool(s) and all(not (0xFE70 <= ord(c) <= 0xFEFC) for c in s)


_FONT_STEM_ALIASES = {
    "amiri": "Amiri-Regular", "amiri#20regular": "Amiri-Regular",
    "amiribold": "Amiri-Bold", "amiri#20bold": "Amiri-Bold",
    "notonaskharabic": "NotoNaskhArabic-Regular",
    "scheherazadenew": "ScheherazadeNew-Regular",
    "notosansarabic": "NotoSansArabic-Regular",
    "cairo": "Cairo-Regular",
    "tinos": "Tinos-Regular", "arimo": "Arimo-Regular",
    "cousine": "Cousine-Regular", "notosans": "NotoSans-Regular",
    "notoserif": "NotoSerif-Regular",
}


def _locate_font_file(base_font: str) -> Path | None:
    """Map a PDF ``/BaseFont`` name back to a bundled file."""
    stem = base_font.split("+")[-1]
    stem = stem.replace("#20", "").replace(" ", "").replace("-", "").lower()
    alias = _FONT_STEM_ALIASES.get(stem)
    if alias:
        path = FONTS_DIR / f"{alias}.ttf"
        if path.exists():
            return path
    for family in FONT_FILES:
        if family.replace(" ", "").lower() in stem:
            for (weight, _style), name in FONT_FILES[family].items():
                if weight == 400:
                    path = FONTS_DIR / f"{name}.ttf"
                    if path.exists():
                        return path
    # Last resort: any bundled face whose family token appears in the name.
    for candidate in sorted(FONTS_DIR.glob("*.ttf")):
        token = candidate.stem.split("-")[0].lower()
        if token and token in stem:
            return candidate
    return None


def _parse_tounicode(data: str) -> dict[int, str]:
    mapping: dict[int, str] = {}

    def hx(s: str) -> str:
        s = s.strip()
        if len(s) % 4:
            s = s.rjust(len(s) + (4 - len(s) % 4), "0")
        return "".join(chr(int(s[i:i + 4], 16)) for i in range(0, len(s), 4))

    for m in re.finditer(r"beginbfchar(.*?)endbfchar", data, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", m.group(1)):
            mapping[int(src, 16)] = hx(dst)
    for m in re.finditer(r"beginbfrange(.*?)endbfrange", data, re.S):
        body = m.group(1)
        for lo_s, hi_s, dst in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", body
        ):
            lo, hi, base = int(lo_s, 16), int(hi_s, 16), int(dst, 16)
            for i in range(hi - lo + 1):
                mapping[lo + i] = chr(base + i)
        for lo_s, hi_s, arr in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", body, re.S
        ):
            lo, hi = int(lo_s, 16), int(hi_s, 16)
            items = re.findall(r"<([0-9A-Fa-f]+)>", arr)
            for i, it in enumerate(items[: hi - lo + 1]):
                mapping[lo + i] = hx(it)
    return mapping


def _render_tounicode(mapping: dict[int, str]) -> str:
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


# Shared across registry instances: shaping a font is expensive.
FontRegistry._GLOBAL_GID_CACHE: dict[tuple[str, tuple[str, ...]], dict[int, str]] = {}


def font_xrefs_of(doc) -> list[int]:
    """Return the xrefs of every font object in ``doc``."""
    out: list[int] = []
    seen: set[int] = set()
    for xref in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(xref, compressed=True)
        except Exception:  # pragma: no cover - defensive
            continue
        if "/BaseFont" in obj and "/Subtype" in obj:
            if xref not in seen:
                seen.add(xref)
                out.append(xref)
    return out
