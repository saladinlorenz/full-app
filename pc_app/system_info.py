"""Informations materiel pour Local Chat.

Utilise la bibliotheque standard et psutil. Aucune dependance ajoutee.
La detection GPU est optionnelle : l'absence de nvidia-smi n'est pas une erreur.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psutil


def _cpu_name() -> str:
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if str(name).strip():
                    return " ".join(str(name).split())
        except (OSError, ImportError, ValueError):
            pass
    name = platform.processor() or platform.machine() or "CPU inconnu"
    return " ".join(str(name).split())


def _gpus() -> list[dict[str, Any]]:
    exe = shutil.which("nvidia-smi")
    if not exe and platform.system() == "Windows":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if candidate.is_file():
            exe = str(candidate)
    if not exe:
        return []
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        result = subprocess.run(
            [
                exe,
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    gpus: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if not parts or not parts[0]:
            continue
        memory_mb: int | None = None
        if len(parts) > 1:
            try:
                memory_mb = int(float(parts[1]))
            except (TypeError, ValueError):
                memory_mb = None
        gpus.append(
            {
                "name": parts[0],
                "memory_mb": memory_mb,
                "driver": parts[2] if len(parts) > 2 else "",
            }
        )
    return gpus


def _recommended(ram_total_mb: int) -> list[dict[str, Any]]:
    recommendations: list[dict[str, Any]] = [
        {
            "model": "Qwen3 0.6B (Q4_K_M)",
            "size_gb": 0.5,
            "use": "chat rapide",
            "note": "Le plus leger : demarrage et reponses rapides sur CPU.",
        },
        {
            "model": "Gemma 3 1B (Q4_K_M)",
            "size_gb": 0.9,
            "use": "chat general",
            "note": "Bon equilibre qualite / vitesse pour un usage quotidien.",
        },
        {
            "model": "Llama 3.2 3B Instruct (Q4_K_M)",
            "size_gb": 2.0,
            "use": "chat general",
            "note": "Plus capable, reste confortable avec 12 Go de RAM.",
        },
        {
            "model": "Qwen2.5-Coder-3B-Instruct (Q4_K_M)",
            "size_gb": 2.0,
            "use": "code",
            "note": "Recommande pour le code : rapide et precis en inference CPU.",
        },
    ]
    if ram_total_mb >= 8000:
        recommendations.append(
            {
                "model": "Qwen2.5-Coder-7B-Instruct (Q4_K_M)",
                "size_gb": 4.5,
                "use": "code",
                "note": "Meilleure qualite de code ; prevoir environ 5 Go de RAM libre.",
            }
        )
    return recommendations


def get_system_info() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    physical = psutil.cpu_count(logical=False) or 0
    logical = psutil.cpu_count(logical=True) or 0
    ram_total_mb = int(round(vm.total / 1024**2))
    ram_available_mb = int(round(vm.available / 1024**2))
    gpus = _gpus()
    return {
        "cpu": _cpu_name(),
        "physical_cores": int(physical),
        "logical_threads": int(logical),
        "ram_total_mb": ram_total_mb,
        "ram_available_mb": ram_available_mb,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "gpus": gpus,
        "gpu_acceleration": False,
        "recommended": _recommended(ram_total_mb),
        "advice": (
            "Inference CPU uniquement : le GPU MX130 2 Go n'est pas utilise. "
            "Privilegie les modeles quantifies Q4_K_M et laisse de la RAM libre."
        ),
    }
