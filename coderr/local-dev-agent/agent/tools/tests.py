from __future__ import annotations

import re

from agent.tools import shell


def run_pytest() -> str:
    return shell.run_command(
        "python -m pytest -q",
        confirm_action="lancer pytest dans le workspace",
        timeout=180,
    )


def run_specific_test(path: str) -> str:
    return shell.run_command(
        f'python -m pytest "{path}" -q',
        confirm_action=f"lancer pytest sur {path}",
        timeout=180,
    )


def parse_test_output(output: str) -> str:
    passed = re.search(r"(\d+) passed", output)
    failed = re.search(r"(\d+) failed", output)
    errors = re.search(r"(\d+) error", output)
    skipped = re.search(r"(\d+) skipped", output)
    summary = (
        f"Réussis : {passed.group(1) if passed else 0} | "
        f"Échoués : {failed.group(1) if failed else 0} | "
        f"Erreurs : {errors.group(1) if errors else 0} | "
        f"Ignorés : {skipped.group(1) if skipped else 0}"
    )
    failures = list_failing_tests(output)
    if failures and not failures.startswith("Aucun"):
        summary += f"\nTests en échec :\n{failures}"
    return summary


def list_failing_tests(output: str) -> str:
    failing = [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith(("FAILED", "ERROR"))
    ]
    if not failing:
        no_test = re.search(r"collected 0 items", output)
        if no_test:
            return "Aucun test collecté."
        return "Aucun test en échec."
    return "\n".join(failing[:30])
