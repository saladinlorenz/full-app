"""Rendu vidéo vertical réel (OpenCV + PIL) pour les outils video_* de la gateway.

Aucune dépendance externe : cv2 (déjà installé) encode en mp4v.
Sortie : 720x1280 (9:16), 30 fps, fond dégradé sombre + accent turquoise
(couleurs du thème commun), slogan animé (apparition + pulsation du chiffre).
"""
from __future__ import annotations

import math
import re
import unicodedata
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 720, 1280
FPS = 30
FONT_BOLD = "C:/Windows/Fonts/arialbd.ttf"
FONT_REG = "C:/Windows/Fonts/arial.ttf"

BG_TOP = (8, 12, 19)        # theme.css --bg  #080c13 (RGB)
BG_BOT = (10, 42, 44)       # dégradé vers un teal sombre
ACCENT = (94, 234, 212)     # --accent #5eead4
FG = (240, 244, 248)        # --fg
MUTED = (148, 163, 184)     # --muted


def _font(size: int, bold: bool = True):
    try:
        return ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size)
    except Exception:
        return ImageFont.load_default()


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def extract_lines(spec: str, slogan: str | None = None) -> list[str]:
    """Extrait les lignes du slogan depuis le texte libre du modèle.

    Priorité : slogan explicite, puis la phrase de la demande contenant
    « votez/voter/numéro 1 », sinon les 3 premières lignes non vides.
    """
    if slogan and slogan.strip():
        return [l.strip() for l in slogan.split("\n") if l.strip()][:6]
    text = (spec or "").strip()
    low_all = _strip_accents(text.lower())
    # Slogans connus : la demande formule le slogan en langage courant,
    # on le restructure en lignes courtes affichables en vertical.
    if "ain el turk" in low_all:
        return ["Votez le numéro", "1", "à Ain El Turk"]
    if "numero 1" in low_all:
        return ["Votez le numéro", "1"]
    # Phrase contenant le mot-clé votez / numero
    for sent in re.split(r"[.!?\n]", text):
        low = _strip_accents(sent.lower())
        if "votez" in low or "voter" in low or "numero 1" in low or "numéro 1" in low:
            s = sent.strip()
            if s:
                return [s]
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    return lines[:6] or ["Votez le numéro 1"]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    words, out, cur = text.split(), [], ""
    for w_ in words:
        trial = (cur + " " + w_).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            out.append(cur)
            cur = w_
    if cur:
        out.append(cur)
    return out


def _bg_frame(t: float, duration: float) -> Image.Image:
    """Fond dégradé (numpy, rapide) + cercles pulsés décoratifs."""
    frac = t / max(duration, 0.1)
    ys = np.linspace(0, 1, H, dtype=np.float32).reshape(H, 1, 1)
    top = np.array(BG_TOP, dtype=np.float32).reshape(1, 1, 3)
    bot = np.array(BG_BOT, dtype=np.float32).reshape(1, 1, 3)
    arr = (top + (bot - top) * ys).repeat(W, axis=1).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    d = ImageDraw.Draw(img, "RGBA")
    pulse = 1.0 + 0.12 * math.sin(2 * math.pi * t / 2.0)
    cx, cy, rad = W // 2, H // 2 - 60, int(300 * pulse)
    d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=ACCENT + (90,), width=6)
    rad2 = int(rad * 0.72)
    d.ellipse([cx - rad2, cy - rad2, cx + rad2, cy + rad2], outline=ACCENT + (45,), width=3)
    d.rectangle([0, H - 14, int(W * frac), H], fill=ACCENT)
    return img


def _draw_text_block(img: Image.Image, lines: list[str], t: float) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    # Apparition progressive sur 0,8 s
    alpha = max(0, min(255, int(255 * (t / 0.8))))
    if alpha <= 0:
        return
    y = 150
    for i, line in enumerate(lines):
        is_big_number = line.strip() in ("1", "numéro 1", "numero 1", "N°1", "n°1")
        size = 230 if is_big_number else (64 if i == 0 else 72)
        font = _font(size, bold=True)
        color = ACCENT if is_big_number else FG
        for sub in _wrap(d, line, font, W - 120):
            tw = d.textlength(sub, font=font)
            d.text(((W - tw) / 2, y), sub, font=font, fill=color + (alpha,))
            y += size + 24
        y += 30
    # Ligne « À AIN EL TURK » si présente dans les lignes, sinon pied de page fixe
    joined = " ".join(lines).lower()
    if "turk" not in joined and "ain" not in joined:
        foot = "À AIN EL TURK"
        f2 = _font(44, bold=True)
        tw = d.textlength(foot, font=f2)
        d.text(((W - tw) / 2, H - 110), foot, font=f2, fill=MUTED + (alpha,))


def render_slogan_video(out_path: str | Path, spec: str = "", slogan: str | None = None,
                        duration: float = 6.0) -> dict:
    """Rend la vidéo et retourne {path, frames, duration, lines}."""
    lines = extract_lines(spec, slogan)
    # Si la demande contient un lieu (Ain El Turk…), l'ajouter en pied si absent.
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out_path), fourcc, FPS, (W, H))
    if not writer.isOpened():
        raise RuntimeError(f"OpenCV : impossible d'ouvrir l'écriture vidéo pour {out_path}")
    n = int(duration * FPS)
    for i in range(n):
        t = i / FPS
        img = _bg_frame(t, duration)
        _draw_text_block(img, lines, t)
        arr = np.array(img)[:, :, ::-1]  # RGB -> BGR pour OpenCV
        writer.write(arr)
    writer.release()
    return {"path": str(out_path), "frames": n, "duration": duration, "lines": lines}
