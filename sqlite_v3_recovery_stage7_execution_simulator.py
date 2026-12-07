#!/usr/bin/env python3
"""Stage 7 recovery execution outcome simulator.

Simulation only.
No subprocess, database writes or network access.
"""

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)


def simulate(handoff, outcome):
    """Classify a supplied simulated execution outcome."""

    if not isinstance(handoff, dict):
        raise ValueError("Invalid handoff")

    if handoff.get("execution_enabled") is not False:
        raise RuntimeError("Execution-disabled handoff required")

    if handoff.get("mode") != "CLONE_ONLY_HANDOFF":
        raise RuntimeError("Invalid handoff mode")

    validate_paths(
        handoff["weather"],
        handoff["checkpoints"],
    )

    command = handoff.get("command")

    if not isinstance(command, list):
        raise ValueError("Invalid recovery command")

    if "--commit" in command:
        raise RuntimeError("Commit flag prohibited")

    if not isinstance(outcome, dict):
        raise ValueError("Invalid simulated outcome")

    kind = outcome.get("kind")

    if kind == "SUCCESS":
        if outcome.get("returncode") != 0:
            raise ValueError("Success requires zero exit code")

        return {
            "status": "VERIFY_REQUIRED",
            "reason": "Simulated recovery completed",
            "execution_enabled": False,
        }

    if kind == "FAILURE":
        code = outcome.get("returncode")

        if (
            not isinstance(code, int)
            or isinstance(code, bool)
            or code == 0
        ):
            raise ValueError("Failure requires non-zero exit code")

        return {
            "status": "RECONCILIATION_REQUIRED",
            "reason": "Simulated subprocess failure",
            "execution_enabled": False,
        }

    if kind == "TIMEOUT":
        return {
            "status": "RECONCILIATION_REQUIRED",
            "reason": "Simulated subprocess timeout",
            "execution_enabled": False,
        }

    if kind == "INTERRUPTED":
        return {
            "status": "RECONCILIATION_REQUIRED",
            "reason": "Simulated interrupted execution",
            "execution_enabled": False,
        }

    raise ValueError("Unsupported simulated outcome")
