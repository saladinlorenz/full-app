"""Security and privacy: passwords, permission bits, and content sanitising.

Sanitising runs through pikepdf so it can reach objects PyMuPDF does not
expose: document-level JavaScript, OpenAction, AA hooks, embedded files and
metadata.  Nothing here ever phones home; everything is local file surgery.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

logger = logging.getLogger(__name__)

try:
    import pikepdf
except Exception:  # pragma: no cover - optional dependency
    pikepdf = None  # type: ignore[assignment]


# ------------------------------------------------------------- encryption

@dataclass
class SecurityInfo:
    encrypted: bool = False
    needs_password: bool = False
    permissions: int = 0
    can_print: bool = True
    can_modify: bool = True
    can_copy: bool = True
    can_annotate: bool = True
    authenticated: bool = False


def security_info(doc) -> SecurityInfo:
    enc = bool(getattr(doc, "is_encrypted", False))
    info = SecurityInfo(encrypted=enc)
    if not enc:
        info.authenticated = True
        return info
    info.needs_password = not doc.authenticate("")
    perms = int(getattr(doc, "permissions", 0) or 0)
    info.permissions = perms
    # PyMuPDF permission bits (PDF 2.0 style values).
    info.can_print = bool(perms & (1 << 2)) or perms == 0
    info.can_modify = bool(perms & (1 << 3)) or perms == 0
    info.can_copy = bool(perms & (1 << 4)) or perms == 0
    info.can_annotate = bool(perms & (1 << 5)) or perms == 0
    info.authenticated = not info.needs_password
    return info


def authenticate(doc, password: str) -> bool:
    """Try an owner/user password; True when the document opens."""
    if not getattr(doc, "is_encrypted", False):
        return True
    try:
        return bool(doc.authenticate(password or ""))
    except Exception as exc:
        logger.debug("authenticate failed: %s", exc)
        return False


def encrypt_doc(doc, out_path: str | Path, *, user_pw: str = "",
                owner_pw: str = "", permissions: int | None = None) -> Path:
    """Save an encrypted copy (AES-256).  ``permissions`` uses PyMuPDF bits."""
    if permissions is None:
        # Print + copy + annotate allowed, nothing else fancy.
        permissions = (
            pymupdf.PDF_PERM_PRINT
            | pymupdf.PDF_PERM_COPY
            | pymupdf.PDF_PERM_ANNOTATE
            | pymupdf.PDF_PERM_FORM
        )
    owner = owner_pw or user_pw
    doc.save(
        str(out_path),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw=user_pw,
        owner_pw=owner,
        permissions=permissions,
        garbage=3,
        deflate=True,
    )
    return Path(out_path)


def decrypt_doc(doc, out_path: str | Path, password: str = "") -> Path:
    """Save an unencrypted copy (requires a successful authenticate first)."""
    if getattr(doc, "is_encrypted", False):
        if not doc.authenticate(password or ""):
            raise ValueError("Cannot decrypt: wrong or missing password.")
    doc.save(str(out_path), encryption=pymupdf.PDF_ENCRYPT_NONE,
             garbage=3, deflate=True)
    return Path(out_path)


# -------------------------------------------------------------- sanitising

@dataclass
class SanitizeReport:
    javascript_removed: int = 0
    openaction_removed: int = 0
    aa_removed: int = 0
    embedded_removed: int = 0
    metadata_cleared: bool = False
    links_removed: int = 0
    actions_removed: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return (self.javascript_removed + self.openaction_removed + self.aa_removed
                + self.embedded_removed + self.links_removed + self.actions_removed
                + (1 if self.metadata_cleared else 0))


def sanitize(path_in: str | Path, path_out: str | Path, *,
             clear_metadata: bool = True,
             remove_javascript: bool = True,
             remove_embedded: bool = True,
             remove_links: bool = False,
             remove_form_fields: bool = False) -> SanitizeReport:
    """Strip active content from a PDF file using pikepdf.

    Works on the file (not an open PyMuPDF document) so the caller can decide
    when to replace the session's copy.
    """
    report = SanitizeReport()
    if pikepdf is None:  # pragma: no cover - optional dependency
        report.warnings.append("pikepdf is not installed; sanitising skipped.")
        return report

    with pikepdf.open(str(path_in), allow_overwriting_input=True) as pdf:
        root = pdf.Root

        if remove_javascript:
            for name in ("JavaScript",):
                try:
                    if "/Names" in root and name in root.Names:
                        del root.Names[name]
                        report.javascript_removed += 1
                except Exception as exc:  # pragma: no cover - defensive
                    report.warnings.append(f"JavaScript names: {exc}")
            try:
                if "/OpenAction" in root and isinstance(root.OpenAction, pikepdf.Array):
                    pass
            except Exception:  # pragma: no cover - defensive
                pass
            # Per-object /AA hooks anywhere in the file (collect first: mutating
            # the object store while iterating it is unsafe).
            try:
                targets = []
                for obj in pdf.objects:
                    try:
                        if isinstance(obj, pikepdf.Dictionary) and "/AA" in obj:
                            targets.append(obj)
                    except Exception:  # pragma: no cover - skip weird objects
                        continue
                for obj in targets:
                    try:
                        del obj["/AA"]
                        report.aa_removed += 1
                    except Exception:  # pragma: no cover - defensive
                        continue
            except Exception as exc:  # pragma: no cover - defensive
                report.warnings.append(f"AA scan: {exc}")

        if remove_javascript:
            try:
                # Any document-level OpenAction is removed: it can auto-run
                # JavaScript or jump the reader somewhere unexpected.
                if "/OpenAction" in root:
                    del root["/OpenAction"]
                    report.openaction_removed += 1
            except Exception as exc:  # pragma: no cover - defensive
                report.warnings.append(f"OpenAction: {exc}")

        if remove_embedded:
            try:
                if "/Names" in root and "/EmbeddedFiles" in root.Names:
                    del root.Names["/EmbeddedFiles"]
                    report.embedded_removed += 1
            except Exception as exc:  # pragma: no cover - defensive
                report.warnings.append(f"Embedded files: {exc}")

        if clear_metadata:
            for key in ("/Title", "/Author", "/Subject", "/Keywords", "/Creator",
                        "/Producer", "/CreationDate", "/ModDate", "/Trapped"):
                try:
                    if key in root.get("/Info", {}):
                        del root.Info[key]
                        report.metadata_cleared = True
                except Exception:  # pragma: no cover - defensive
                    continue
            try:
                if "/Info" in root and len(root.Info.keys()) == 0:
                    del root["/Info"]
            except Exception:  # pragma: no cover - defensive
                pass

        if remove_links:
            removed = 0
            for page in pdf.pages:
                try:
                    if "/Annots" in page:
                        keep = [
                            a for a in page.Annots
                            if not (isinstance(a, pikepdf.Dictionary)
                                    and a.get("/Subtype") == "/Link")
                        ]
                        removed += len(page.Annots) - len(keep)
                        if keep:
                            page.Annots = pikepdf.Array(keep)
                        else:
                            del page["/Annots"]
                except Exception:  # pragma: no cover - defensive
                    continue
            report.links_removed = removed

        if remove_form_fields:
            try:
                if "/AcroForm" in root:
                    del root["/AcroForm"]
                    report.actions_removed += 1
            except Exception as exc:  # pragma: no cover - defensive
                report.warnings.append(f"AcroForm: {exc}")

        pdf.save(str(path_out),
                 linearize=False,
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)
    return report


def strip_metadata(path_in: str | Path, path_out: str | Path) -> bool:
    """Convenience wrapper: only clear the Info dictionary."""
    rep = sanitize(path_in, path_out, clear_metadata=True, remove_javascript=False,
                   remove_embedded=False)
    return rep.metadata_cleared


def inject_metadata(path_in: str | Path, path_out: str | Path,
                    metadata: dict[str, Any]) -> Path:
    """Set/replace document info metadata (title, author, ...)."""
    if pikepdf is None:  # pragma: no cover - optional dependency
        raise RuntimeError("pikepdf is not installed")
    keys = {
        "title": "/Title", "author": "/Author", "subject": "/Subject",
        "keywords": "/Keywords", "creator": "/Creator", "producer": "/Producer",
    }
    with pikepdf.open(str(path_in), allow_overwriting_input=True) as pdf:
        info = pdf.trailer.get("/Info")
        if info is None or not isinstance(info, pikepdf.Dictionary):
            info = pdf.make_indirect(pikepdf.Dictionary())
            pdf.trailer["/Info"] = info
        for k, v in metadata.items():
            pdf_key = keys.get(k)
            if pdf_key and v:
                info[pdf_key] = str(v)
        pdf.save(str(path_out))
    return Path(path_out)
