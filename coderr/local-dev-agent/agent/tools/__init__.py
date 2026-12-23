"""Outils de l'agent et registre d'exécution."""

from __future__ import annotations

from typing import Any, Callable

from agent.memory import record_decision_tool
from agent.tools import files, shell, adb, git, python, tests

TOOLS: dict[str, Callable[..., str]] = {
    "record_decision": record_decision_tool,
    "list_files": files.list_files,
    "read_file": files.read_file,
    "write_file": files.write_file,
    "create_file": files.create_file,
    "str_replace": files.str_replace,
    "append_file": files.append_file,
    "delete_file": files.delete_file,
    "rename_file": files.rename_file,
    "search_in_files": files.search_in_files,
    "get_project_tree": files.get_project_tree,
    "run_cmd": shell.run_cmd,
    "run_powershell": shell.run_powershell,
    "run_shell": shell.run_shell,
    "run_python_file": shell.run_python_file,
    "run_pip": shell.run_pip,
    "git_status": git.git_status,
    "git_init": git.git_init,
    "git_add_all": git.git_add_all,
    "git_commit": git.git_commit,
    "git_diff": git.git_diff,
    "git_log": git.git_log,
    "run_git": git.run_git,
    "run_pytest": tests.run_pytest,
    "run_specific_test": tests.run_specific_test,
    "parse_test_output": tests.parse_test_output,
    "list_failing_tests": tests.list_failing_tests,
    "adb_devices": adb.adb_devices,
    "adb_shell": adb.adb_shell,
    "adb_push": adb.adb_push,
    "adb_pull": adb.adb_pull,
    "adb_install": adb.adb_install,
    "adb_logcat": adb.adb_logcat,
    "run_adb": adb.run_adb,
    "detect_python_project": python.detect_python_project,
    "detect_requirements": python.detect_requirements,
    "create_venv": python.create_venv,
    "install_requirements": python.install_requirements,
    "run_script": python.run_script,
}


def execute_tool(name: str, args: dict[str, Any]) -> str:
    """Exécute un outil du registre ; ne lève jamais d'exception."""
    tool = TOOLS.get(name)
    if tool is None:
        return f"ERREUR : outil inconnu '{name}'. Outils : {', '.join(sorted(TOOLS))}"
    try:
        return str(tool(**args))
    except TypeError as error:
        return f"ERREUR : arguments invalides pour '{name}' : {error}"
    except ValueError as error:
        return f"ERREUR : {error}"
    except Exception as error:  # noqa: BLE001 - on veut toujours un message clair
        return f"ERREUR : '{name}' a échoué : {error}"
