"""Adaptateur PDFSurgeon (port 5100) pour l'orchestrateur.

PDFSurgeon est la seule app qui sait vraiment MODIFIER un PDF (OCR, remplacement
de texte, fusion, sécurisation, optimisation, annotations). Contrat réel vérifié
dans CONNEXIONS.md :

  * `POST /api/upload` (multipart `file`) -> `{session, csrf, pages, ...}`
  * toute MUTATION exige l'en-tête **`X-PS-CSRF: <csrf>`** (pas X-CSRF-Token)
  * `GET /api/sessions/<sid>/download` renvoie le PDF final
  * une session = un document de travail (fichiers dans %TEMP%/pdfsurgeon_sessions)

L'adaptateur gère lui-même la session + le jeton, téléverse, appelle la vraie
route, récupère le résultat dans `shared/pdf/` et ferme la session.
"""
from __future__ import annotations

import json
import mimetypes
import os
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx

PS = "http://127.0.0.1:5100"
SHARED_PDF = Path("shared/pdf")


def _local(path: str) -> Optional[Path]:
    """Résout un chemin d'entrée relatif à shared/ (ou absolu existant).

    Les uploads du portail vivent dans shared/uploads/ et ne doivent pas être
    confondus avec shared/pdf/. On teste donc le chemin tel quel avant les
    replis historiques.
    """
    p = Path(str(path).replace("\\", "/"))
    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.extend([
            p,
            Path("shared/pdf") / p.name if p.name else None,
            Path("shared/uploads") / p.name if p.name else None,
            Path("shared") / p,
            Path("shared/pdf") / p,
        ])
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand)
    return None


def _multipart(fields: Dict[str, str], files: list[tuple[str, Path]]) -> Tuple[bytes, str]:
    boundary = "----psu" + uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                f"{v}\r\n").encode("utf-8")
    for name, path in files:
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{path.name}\"\r\nContent-Type: {ctype}\r\n\r\n").encode("utf-8")
        out += path.read_bytes() + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"


class Session:
    """Session PDFSurgeon : upload, appels CSRF, téléchargement, fermeture."""

    def __init__(self, sid: str, csrf: str, name: str, pages: int) -> None:
        self.sid = sid
        self.csrf = csrf
        self.name = name
        self.pages = pages

    @classmethod
    async def open(cls, client: httpx.AsyncClient, path: Path) -> "Session":
        body, ctype = _multipart({}, [("file", path)])
        r = await client.post(f"{PS}/api/upload", content=body, headers={"Content-Type": ctype})
        if r.status_code != 200:
            raise RuntimeError(f"PDFSurgeon upload HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        return cls(d["session"], d["csrf"], d.get("name") or path.name, int(d.get("pages") or 0))

    async def post(self, client: httpx.AsyncClient, route: str, payload: dict | None = None,
                   files: list[tuple[str, Path]] | None = None,
                   fields: Dict[str, str] | None = None) -> dict:
        headers = {"X-PS-CSRF": self.csrf}
        if files is not None:
            body, ctype = _multipart(fields or {}, files)
            r = await client.post(f"{PS}{route}", content=body,
                                  headers={**headers, "Content-Type": ctype})
        else:
            r = await client.post(f"{PS}{route}", json=payload or {}, headers=headers)
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text[:300]}
        if r.status_code >= 400:
            raise RuntimeError(f"PDFSurgeon {route} HTTP {r.status_code}: "
                               f"{data.get('error') or data.get('description') or data}")
        return data

    async def download(self, client: httpx.AsyncClient, dest: Path) -> Path:
        r = await client.get(f"{PS}/api/sessions/{self.sid}/download",
                             headers={"X-PS-CSRF": self.csrf})
        if r.status_code != 200 or not r.content.startswith(b"%PDF"):
            raise RuntimeError(f"PDFSurgeon download HTTP {r.status_code} "
                               f"({len(r.content)} octets)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
        return dest

    async def close(self, client: httpx.AsyncClient) -> None:
        try:
            await client.post(f"{PS}/api/sessions/{self.sid}/close", json={},
                              headers={"X-PS-CSRF": self.csrf})
        except httpx.HTTPError:
            pass


async def _with_session(path: Path, coro_factory) -> Any:
    """Ouvre une session, exécute, ferme toujours."""
    async with httpx.AsyncClient(timeout=300) as client:
        sess = await Session.open(client, path)
        try:
            return await coro_factory(client, sess)
        finally:
            await sess.close(client)


# --------------------------------------------------------------------- outils

async def tool_pdf_ocr(args: Dict[str, Any]) -> str:
    """OCR d'un PDF (page ou toutes) -> texte dans la réponse + PDF texte à jour."""
    src = _local(str(args.get("file") or ""))
    if src is None:
        return f"Erreur: fichier introuvable: {args.get('file')}"
    lang = str(args.get("lang") or "latin")
    lang = lang if lang in ("ar", "latin", "ara", "fra") else "latin"
    page = args.get("page")

    async def run(client: httpx.AsyncClient, sess: Session) -> str:
        pages = [int(page)] if page is not None else list(range(sess.pages or 1))
        texts = []
        for pno in pages[:20]:
            d = await sess.post(client, f"/api/sessions/{sess.sid}/pages/{pno}/ocr",
                                {"lang": lang, "dpi": int(args.get("dpi") or 200)})
            # La route OCR renvoie les statistiques ; le texte reconnu se lit
            # ensuite via la route /text (verifie sur le vrai serveur).
            txt = ""
            try:
                t = await client.get(f"{PS}/api/sessions/{sess.sid}/pages/{pno}/text",
                                     headers={"X-PS-CSRF": sess.csrf}, timeout=120)
                if t.status_code == 200:
                    lines = (t.json() or {}).get("lines") or d.get("lines") or []
                    txt = "\n".join(str(l.get("text") or "") for l in lines).strip()
            except Exception:
                lines = d.get("lines") or []
                txt = "\n".join(str(l.get("text") or "") for l in lines).strip()
            conf = d.get("mean_confidence")
            suffix = f" (confiance {conf})" if conf is not None else ""
            texts.append(f"[page {pno + 1}{suffix}] {txt}")
        dest = SHARED_PDF / f"{src.stem}_ocr.pdf"
        await sess.download(client, dest)
        return (f"OCR PDFSurgeon ({lang}) sur {len(pages)} page(s) de {src.name} — "
                f"copie dans {dest.as_posix()}:\n" + "\n".join(texts)[:3000])

    try:
        return await _with_session(src, run)
    except (RuntimeError, httpx.HTTPError) as exc:
        return f"Erreur: {exc}"


async def tool_pdf_replace(args: Dict[str, Any]) -> str:
    """Remplace du texte dans un PDF (vraie route /find + /replace)."""
    src = _local(str(args.get("file") or ""))
    if src is None:
        return f"Erreur: fichier introuvable: {args.get('file')}"
    old = str(args.get("old") or "")
    new = str(args.get("new") or "")
    if not old:
        return "Erreur: 'old' est requis pour pdf_replace_text."

    async def run(client: httpx.AsyncClient, sess: Session) -> str:
        found = await sess.post(client, f"/api/sessions/{sess.sid}/find", {"query": old})
        count = int(found.get("count") or 0)
        if count == 0:
            return f"Aucune occurrence de '{old}' dans {src.name} (rien modifié)."
        # Remplacement sur toutes les pages trouvées
        res = await sess.post(client, f"/api/sessions/{sess.sid}/replace",
                              {"query": old, "replacement": new, "all": True,
                               "apply": True})
        if not res.get("applied"):
            return (f"Erreur: PDFSurgeon n'a pas appliqué le remplacement de '{old}' "
                    f"dans {src.name} (applied=false).")
        dest = SHARED_PDF / f"{src.stem}_remplace.pdf"
        await sess.download(client, dest)
        done = res.get("replacements", count)
        return (f"{done} occurrence(s) de '{old}' remplacée(s) par '{new}' dans {src.name} — "
                f"résultat: {dest.as_posix()} (applied=true).")

    try:
        return await _with_session(src, run)
    except (RuntimeError, httpx.HTTPError) as exc:
        return f"Erreur: {exc}"


async def tool_pdf_merge(args: Dict[str, Any]) -> str:
    """Fusionne plusieurs PDF en un seul (routes upload + /merge + download)."""
    files = args.get("files") or []
    if isinstance(files, str):
        files = [f.strip() for f in files.split(",") if f.strip()]
    if len(files) < 2:
        return "Erreur: 'files' doit contenir au moins 2 PDF."
    paths = []
    for f in files:
        p = _local(str(f))
        if p is None:
            return f"Erreur: fichier introuvable: {f}"
        paths.append(p)

    async def run(client: httpx.AsyncClient, sess: Session) -> str:
        added = await sess.post(client, f"/api/sessions/{sess.sid}/merge",
                                files=[("files", p) for p in paths[1:]])
        dest = SHARED_PDF / f"{paths[0].stem}_fusion.pdf"
        await sess.download(client, dest)
        return (f"Fusion de {len(paths)} PDF ({added.get('added')} page(s) ajoutée(s), "
                f"total {added.get('page_count')}) — résultat: {dest.as_posix()}.")

    try:
        return await _with_session(paths[0], run)
    except (RuntimeError, httpx.HTTPError) as exc:
        return f"Erreur: {exc}"
