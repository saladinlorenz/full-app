from __future__ import annotations

from agent.tools import files, shell


def _adb(command: str, confirm_action: str | None = None, timeout: int | None = None) -> str:
    return shell.run_command(f"adb {command}", confirm_action=confirm_action, timeout=timeout)


def adb_devices() -> str:
    return _adb("devices")


def adb_shell(command: str) -> str:
    return _adb(f'shell "{command}"', confirm_action=f"adb shell : {command}")


def adb_push(local: str, remote: str) -> str:
    source = files.safe_path(local)
    if not source.is_file():
        return f"ERREUR : fichier local introuvable : {local}"
    return _adb(f'push "{source}" "{remote}"', confirm_action=f"adb push {local} -> {remote}")


def adb_pull(remote: str, local: str) -> str:
    destination = files.safe_path(local)
    return _adb(
        f'pull "{remote}" "{destination}"',
        confirm_action=f"adb pull {remote} -> {local}",
    )


def adb_install(apk_path: str) -> str:
    apk = files.safe_path(apk_path)
    if not apk.is_file():
        return f"ERREUR : APK introuvable : {apk_path}"
    return _adb(f'install "{apk}"', confirm_action=f"adb install {apk_path}", timeout=120)


def adb_logcat(limit: int = 100) -> str:
    return _adb(f"logcat -d -t {int(limit)}", timeout=30)


def run_adb(command: str) -> str:
    return _adb(command, confirm_action=f"adb {command}")
