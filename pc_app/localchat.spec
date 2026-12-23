# -*- mode: python ; coding: utf-8 -*-
import importlib.util
from pathlib import Path

"""PyInstaller one-folder spec for Local Chat.

Bundled: server.py, storage.py, system_info.py, web_search.py, pdf_extract.py,
static/ and the Arabic OCR model in models/ocr/.
NOT bundled (external runtime data, kept next to the executable):
  config.json, workspace/, models_gguf/, llama_bin/, data/, .aider-venv/
PyInstaller only collects the datas listed below, so those directories are
never embedded. See BUILD.md for the expected runtime layout.
"""

datas = [
    ("static", "static"),
    ("models/ocr", "models/ocr"),
]

# RapidOCR loads its YAML config and default detection/classification ONNX
# models from its package directory at runtime.
_rapid_spec = importlib.util.find_spec("rapidocr_onnxruntime")
if _rapid_spec is not None and _rapid_spec.origin:
    _rapid_dir = Path(_rapid_spec.origin).parent
    datas += [
        (str(_rapid_dir / "config.yaml"), "rapidocr_onnxruntime"),
        (str(_rapid_dir / "models"), "rapidocr_onnxruntime/models"),
    ]

hiddenimports = [
    # Uvicorn imports its protocol/loop/lifespan implementations dynamically.
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    # PDF/OCR runtime modules.
    "pdf_extract",
    "pymupdf",
    "rapidocr_onnxruntime",
    "onnxruntime",
    "cv2",
    "numpy",
]

excludes = [
    "tests",
    "workspace",
    "models_gguf",
    "data",
    "build",
    "dist",
    "__pycache__",
    ".aider-venv",
    "tkinter",
    "pytest",
    # Present on the dev machine but not used by Local Chat.
    "paddle",
    "paddleocr",
    "paddlex",
    "easyocr",
    "torch",
    "torchvision",
    # PyMuPDF optionally imports this heavy package; excluded so PyMuPDF works
    # without pandas/matplotlib/scipy/pyarrow being bundled.
    "pymupdf4llm",
    "pymupdf.layout",
    "pandas",
    "matplotlib",
    "scipy",
    "pyarrow",
    "PyQt6",
    "PyQt5",
    "PySide6",
    "PySide2",
    "boto3",
    "botocore",
]

a = Analysis(
    ["server.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LocalChat",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LocalChat",
)
