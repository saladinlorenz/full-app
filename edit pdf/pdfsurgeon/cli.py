"""PDFSurgeon command line: batch find/replace and document surgery without
starting the web UI.

Examples
--------
    python cli.py info scan.pdf
    python cli.py replace scan.pdf --find "السلام" --replace "السلام عليكم"
    python cli.py replace-batch ./inbox --find "2025" --replace "2026" --out ./out
    python cli.py search doc.pdf --find "contrat" --json
    python cli.py merge a.pdf b.pdf -o merged.pdf
    python cli.py encrypt doc.pdf --user-pw secret -o locked.pdf
    python cli.py sanitize doc.pdf -o clean.pdf
    python cli.py optimize doc.pdf -o small.pdf --dpi 150

Every command works offline; nothing is ever uploaded anywhere.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Sequence

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pymupdf

from core import optimize as optimize_mod
from core import pages as pages_mod
from core import security as security_mod
from core.fonts import FontRegistry
from core.ocr import ensure_tessdata_env, get_engine, health as ocr_health
from core.text_edit import (
    SearchOptions,
    apply_line_updates,
    extract_page_text,
    plan_batch_replace,
)

logger = logging.getLogger("pdfsurgeon.cli")

_REGISTRY: FontRegistry | None = None


def registry() -> FontRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = FontRegistry()
        _REGISTRY.load()
    return _REGISTRY


# ------------------------------------------------------------------ helpers

def open_doc(path: str | Path, password: str = "") -> pymupdf.Document:
    doc = pymupdf.open(str(path))
    if doc.needs_pass:
        if not password or not doc.authenticate(password):
            doc.close()
            raise SystemExit(f"error: {path} needs a password (use --password)")
    if not doc.is_pdf:
        doc.close()
        raise SystemExit(f"error: {path} is not a PDF")
    return doc


def parse_pages(spec: str | None, total: int) -> list[int]:
    """Parse ``1,3,5-7`` into zero-based indices."""
    if not spec or spec.lower() in ("all", "*"):
        return list(range(total))
    out: list[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            a, b = chunk.split("-", 1)
            lo, hi = int(a), int(b)
        else:
            lo = hi = int(chunk)
        for n in range(lo, hi + 1):
            i = n - 1 if n > 0 else n  # 1-based unless negative (python style)
            if 0 <= i < total and i not in out:
                out.append(i)
    if not out:
        raise SystemExit(f"error: no valid pages in {spec!r} (document has {total})")
    return sorted(out)


def save(doc: pymupdf.Document, out: str | Path, *, password: str = "",
         owner_pw: str = "", encrypt: bool = False) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if encrypt:
        security_mod.encrypt_doc(doc, out, user_pw=password, owner_pw=owner_pw or password)
    else:
        doc.save(str(out), garbage=3, deflate=True, clean=True)
    return out


def emit(data, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    else:
        if isinstance(data, dict):
            for k, v in data.items():
                print(f"{k}: {v}")
        else:
            print(data)


# ----------------------------------------------------------------- commands

def cmd_info(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        stats = optimize_mod.document_stats(doc, args.file)
        stats["security"] = security_mod.security_info(doc).__dict__
        stats["file"] = str(args.file)
        stats["ocr"] = ocr_health()["ocr"]
        emit(stats, args.json)
    finally:
        doc.close()
    return 0


def cmd_search(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        opts = _opts(args)
        results = []
        total = 0
        for pno in parse_pages(args.pages, doc.page_count):
            page = doc.load_page(pno)
            pt = extract_page_text(page, pno)
            for m in pt.find(args.find, opts):
                results.append({
                    "page": pno + 1,
                    "line": m.line_index,
                    "text": m.text,
                    "bbox": [round(v, 2) for v in m.bbox],
                })
                total += 1
        payload = {"query": args.find, "matches": total, "results": results[: args.limit]}
        if args.json:
            emit(payload, True)
        else:
            print(f"{total} match(es) for {args.find!r}")
            for r in results[: args.limit]:
                print(f"  p{r['page']} line {r['line']}: {r['text']}")
        return 0 if total else 1
    finally:
        doc.close()


def cmd_replace(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        opts = _opts(args)
        pnos = parse_pages(args.pages, doc.page_count)
        page_texts = [extract_page_text(doc.load_page(p), p) for p in pnos]
        updates = plan_batch_replace(page_texts, args.find, args.replace, opts)
        if args.preview:
            payload = {
                "file": str(args.file),
                "planned_lines": len(updates),
                "planned_replacements": sum(u.match_count for u in updates),
                "changes": [
                    {"page": u.page_index + 1, "before": u.old_text, "after": u.new_text}
                    for u in updates[:50]
                ],
            }
            emit(payload, args.json)
            return 0
        by_page: dict[int, list] = {}
        for u in updates:
            by_page.setdefault(u.page_index, []).append(u)
        applied = 0
        replaced = 0
        for pno, us in sorted(by_page.items()):
            page = doc.load_page(int(pno))
            pt = next(p for p in page_texts if p.page_index == pno)
            report = apply_line_updates(page, registry(), pt, us,
                                        remove_graphics=args.remove_graphics)
            applied += len(us)
            replaced += sum(u.match_count for u in us)
            for edit in report.edits:
                for w in edit.warnings:
                    print(f"  warning: {w}", file=sys.stderr)
        if applied:
            out = args.out or args.file
            save(doc, out)
        emit({
            "file": str(args.file),
            "lines_changed": applied,
            "replacements": replaced,
            "out": str(args.out or args.file),
        }, args.json)
        return 0
    finally:
        doc.close()


def cmd_replace_batch(args) -> int:
    root = Path(args.dir)
    if not root.is_dir():
        raise SystemExit(f"error: {args.dir} is not a directory")
    files = sorted(root.rglob(args.glob))
    if not files:
        raise SystemExit(f"error: no files matching {args.glob} in {args.dir}")
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for f in files:
        if out_dir:
            target = out_dir / f.name
            if target.resolve() == f.resolve():
                target = out_dir / (f.stem + "_edited.pdf")
        else:
            target = f.with_name(f.stem + "_edited.pdf")
        ns = argparse.Namespace(
            file=str(f), out=str(target), find=args.find, replace=args.replace,
            pages=args.pages, preview=False, password=args.password,
            case_sensitive=args.case_sensitive, regex=args.regex,
            whole_word=args.whole_word, ignore_accents=args.ignore_accents,
            no_arabic_folding=args.no_arabic_folding, limit=args.limit,
            remove_graphics=args.remove_graphics, json=False,
        )
        try:
            cmd_replace(ns)
            summary.append({"file": str(f), "out": str(target), "ok": True})
        except SystemExit as exc:
            summary.append({"file": str(f), "ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - defensive
            summary.append({"file": str(f), "ok": False, "error": str(exc)})
    ok = sum(1 for s in summary if s.get("ok"))
    emit({"total": len(files), "ok": ok, "failed": len(files) - ok,
          "files": summary}, args.json)
    return 0 if ok == len(files) else 1


def cmd_ocr(args) -> int:
    ensure_tessdata_env()
    from core.scan_edit import load_raster
    from core import ocr as ocr_mod

    doc = open_doc(args.file, args.password)
    try:
        engine = get_engine(args.engine)
        if not engine.available():
            raise SystemExit("error: " + engine.install_hint(args.langs)
                             if hasattr(engine, "install_hint")
                             else "error: no OCR engine available")
        lines_out = []
        for pno in parse_pages(args.pages, doc.page_count):
            page = doc.load_page(pno)
            raster = load_raster(page, dpi=args.dpi)
            res = engine.recognize(raster.image, langs=args.langs)
            lines_out.append({
                "page": pno + 1,
                "engine": res.engine,
                "mean_confidence": round(res.mean_confidence, 1),
                "words": [
                    {"text": w.text, "conf": round(w.confidence, 1),
                     "box": [round(v, 2) for v in
                             raster.box_to_page(w.box)]}
                    for w in res.words
                ],
            })
        if args.out:
            Path(args.out).write_text(
                json.dumps(lines_out, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            emit({"out": str(args.out),
                  "pages": len(lines_out),
                  "words": sum(len(p["words"]) for p in lines_out)}, args.json)
        else:
            for p in lines_out:
                print(f"--- page {p['page']} ({p['engine']}, "
                      f"mean {p['mean_confidence']}%) ---")
                print(" ".join(w["text"] for w in p["words"]))
        return 0
    finally:
        doc.close()


def cmd_merge(args) -> int:
    out = pages_mod.merge_files(args.files, args.out)
    emit({"out": str(out), "files": len(args.files)}, args.json)
    return 0


def cmd_split(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        outs = pages_mod.split_document(doc, args.out, every=args.every,
                                        prefix=args.prefix)
        emit({"parts": len(outs), "out": str(args.out),
              "files": [str(p) for p in outs]}, args.json)
    finally:
        doc.close()
    return 0


def cmd_extract(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        pnos = parse_pages(args.pages, doc.page_count)
        out = pages_mod.extract_pages(doc, pnos, args.out)
        emit({"out": str(out), "pages": len(pnos)}, args.json)
    finally:
        doc.close()
    return 0


def cmd_rotate(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        pnos = parse_pages(args.pages, doc.page_count)
        pages_mod.rotate_pages(doc, pnos, args.angle)
        save(doc, args.out or args.file)
        emit({"rotated": len(pnos), "angle": args.angle,
              "out": str(args.out or args.file)}, args.json)
    finally:
        doc.close()
    return 0


def cmd_delete(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        pnos = parse_pages(args.pages, doc.page_count)
        pages_mod.delete_pages(doc, pnos)
        save(doc, args.out or args.file)
        emit({"deleted": len(pnos), "left": doc.page_count,
              "out": str(args.out or args.file)}, args.json)
    finally:
        doc.close()
    return 0


def cmd_flatten(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        pnos = parse_pages(args.pages, doc.page_count)
        for pno in pnos:
            pages_mod.flatten_page(doc.load_page(pno), dpi=args.dpi)
        save(doc, args.out or args.file)
        emit({"flattened": len(pnos), "dpi": args.dpi,
              "out": str(args.out or args.file)}, args.json)
    finally:
        doc.close()
    return 0


def cmd_sanitize(args) -> int:
    out = args.out or str(Path(args.file).with_name(
        Path(args.file).stem + "_clean.pdf"))
    rep = security_mod.sanitize(
        args.file, out,
        clear_metadata=not args.keep_metadata,
        remove_javascript=not args.keep_javascript,
        remove_embedded=not args.keep_embedded,
        remove_links=args.remove_links,
    )
    emit({"out": str(out), "removed": rep.total, **rep.__dict__}, args.json)
    return 0


def cmd_optimize(args) -> int:
    out = args.out or str(Path(args.file).with_name(
        Path(args.file).stem + "_small.pdf"))
    rep = optimize_mod.optimize_file(
        args.file, out, target_dpi=args.dpi, jpeg_quality=args.quality,
    )
    emit({
        "out": out,
        "size_before": rep.size_before,
        "size_after": rep.size_after,
        "saved_percent": round(rep.saved_percent, 1),
        "images_downsampled": rep.images_downsampled,
        "fonts_subset": rep.fonts_subset,
    }, args.json)
    return 0


def cmd_encrypt(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        out = args.out or str(Path(args.file).with_name(
            Path(args.file).stem + "_locked.pdf"))
        security_mod.encrypt_doc(doc, out, user_pw=args.user_pw,
                                 owner_pw=args.owner_pw or args.user_pw)
        emit({"out": str(out), "encrypted": True}, args.json)
    finally:
        doc.close()
    return 0


def cmd_decrypt(args) -> int:
    doc = open_doc(args.file, args.password)
    try:
        out = args.out or str(Path(args.file).with_name(
            Path(args.file).stem + "_open.pdf"))
        security_mod.decrypt_doc(doc, out, password=args.password)
        emit({"out": str(out), "encrypted": False}, args.json)
    finally:
        doc.close()
    return 0


def cmd_fields(args) -> int:
    from core import forms as forms_mod
    doc = open_doc(args.file, args.password)
    try:
        if args.set:
            for pair in args.set:
                if "=" not in pair:
                    raise SystemExit(f"error: --set expects name=value, got {pair!r}")
                name, value = pair.split("=", 1)
                ok = forms_mod.fill_field(doc, name, value)
                if not ok:
                    print(f"warning: field {name!r} not found", file=sys.stderr)
            save(doc, args.out or args.file)
        fields = forms_mod.fields_payload(doc)
        emit({"fields": fields, "count": len(fields)}, args.json or not args.set)
    finally:
        doc.close()
    return 0


# --------------------------------------------------------------- option glue

def _opts(args) -> SearchOptions:
    return SearchOptions(
        case_sensitive=getattr(args, "case_sensitive", False),
        arabic_folding=not getattr(args, "no_arabic_folding", False),
        strip_accents=getattr(args, "ignore_accents", False),
        whole_word=getattr(args, "whole_word", False),
        regex=getattr(args, "regex", False),
        limit=getattr(args, "limit", 5000),
    )


def _add_search_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--case-sensitive", action="store_true")
    p.add_argument("--regex", action="store_true",
                   help="treat --find as a Python regular expression")
    p.add_argument("--whole-word", action="store_true")
    p.add_argument("--ignore-accents", action="store_true",
                   help="match 'e' against 'e' (French)")
    p.add_argument("--no-arabic-folding", action="store_true",
                   help="keep harakat/alef variants significant")
    p.add_argument("--limit", type=int, default=5000)
    p.add_argument("--password", default="", help="password for encrypted PDFs")
    p.add_argument("--json", action="store_true", help="machine readable output")


# -------------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pdfsurgeon",
        description="Local, offline PDF surgery: batch replace, OCR, merge, "
                    "encrypt, sanitize, optimize.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("info", help="document stats and capabilities")
    s.add_argument("file")
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_info)

    s = sub.add_parser("search", help="find occurrences and print them")
    s.add_argument("file")
    s.add_argument("--find", required=True)
    s.add_argument("--pages", default="all")
    s.add_argument("--limit", type=int, default=200)
    _add_search_flags(s)
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("replace", help="batch find/replace inside a PDF")
    s.add_argument("file")
    s.add_argument("--find", required=True)
    s.add_argument("--replace", required=True)
    s.add_argument("--out", default=None, help="output file (default: in place)")
    s.add_argument("--pages", default="all")
    s.add_argument("--preview", action="store_true",
                   help="show what would change without writing")
    s.add_argument("--remove-graphics", action="store_true",
                   help="also delete vector graphics inside edited lines")
    _add_search_flags(s)
    s.set_defaults(func=cmd_replace)

    s = sub.add_parser("replace-batch", help="run replace over many files")
    s.add_argument("dir")
    s.add_argument("--find", required=True)
    s.add_argument("--replace", required=True)
    s.add_argument("--glob", default="*.pdf")
    s.add_argument("--out", default=None, help="output directory")
    s.add_argument("--pages", default="all")
    _add_search_flags(s)
    s.set_defaults(func=cmd_replace_batch)

    s = sub.add_parser("ocr", help="OCR pages and print/save word boxes")
    s.add_argument("file")
    s.add_argument("--lang", dest="langs", default="ara+fra")
    s.add_argument("--engine", default=None)
    s.add_argument("--dpi", type=int, default=300)
    s.add_argument("--pages", default="all")
    s.add_argument("--out", default=None, help="write JSON instead of text")
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_ocr)

    s = sub.add_parser("merge", help="concatenate PDFs")
    s.add_argument("files", nargs="+")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_merge)

    s = sub.add_parser("split", help="split into chunks of N pages")
    s.add_argument("file")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--every", type=int, default=1)
    s.add_argument("--prefix", default="part")
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_split)

    s = sub.add_parser("extract", help="extract selected pages to a new PDF")
    s.add_argument("file")
    s.add_argument("--pages", required=True, help="e.g. 1,3,5-7")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_extract)

    s = sub.add_parser("rotate", help="rotate pages")
    s.add_argument("file")
    s.add_argument("--pages", default="all")
    s.add_argument("--angle", type=int, default=90)
    s.add_argument("--out", default=None)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_rotate)

    s = sub.add_parser("delete", help="delete pages")
    s.add_argument("file")
    s.add_argument("--pages", required=True)
    s.add_argument("--out", default=None)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_delete)

    s = sub.add_parser("flatten", help="rasterise pages into single images")
    s.add_argument("file")
    s.add_argument("--pages", default="all")
    s.add_argument("--dpi", type=int, default=300)
    s.add_argument("--out", default=None)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_flatten)

    s = sub.add_parser("sanitize", help="strip JS, metadata, embedded files")
    s.add_argument("file")
    s.add_argument("-o", "--out", default=None)
    s.add_argument("--keep-metadata", action="store_true")
    s.add_argument("--keep-javascript", action="store_true")
    s.add_argument("--keep-embedded", action="store_true")
    s.add_argument("--remove-links", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sanitize)

    s = sub.add_parser("optimize", help="downsample images, subset fonts")
    s.add_argument("file")
    s.add_argument("-o", "--out", default=None)
    s.add_argument("--dpi", type=int, default=150)
    s.add_argument("--quality", type=int, default=80)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_optimize)

    s = sub.add_parser("encrypt", help="save with an AES-256 password")
    s.add_argument("file")
    s.add_argument("--user-pw", required=True)
    s.add_argument("--owner-pw", default="")
    s.add_argument("-o", "--out", default=None)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_encrypt)

    s = sub.add_parser("decrypt", help="save without a password")
    s.add_argument("file")
    s.add_argument("--password", required=True)
    s.add_argument("-o", "--out", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_decrypt)

    s = sub.add_parser("fields", help="list or fill AcroForm fields")
    s.add_argument("file")
    s.add_argument("--set", action="append", default=[],
                   help="name=value (repeatable)")
    s.add_argument("--out", default=None)
    s.add_argument("--password", default="")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_fields)

    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return int(args.func(args) or 0)
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover - top level guard
        print(f"error: {exc}", file=sys.stderr)
        if args.verbose:
            raise
        return 2


if __name__ == "__main__":
    sys.exit(main())
