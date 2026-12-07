#!/usr/bin/env python3
"""Stage 7 locked execution simulation.

No recovery subprocess, database writes or network requests.
"""

from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage7_execution_simulator import simulate


def run_locked_simulation(handoff, outcome, lock_path):
    """Hold the Stage 7 lock throughout simulated execution."""

    with execution_lock(lock_path):
        result = simulate(handoff, outcome)

        if result["execution_enabled"] is not False:
            raise RuntimeError(
                "Simulation unexpectedly enabled execution"
            )

        if result["status"] not in (
            "VERIFY_REQUIRED",
            "RECONCILIATION_REQUIRED",
        ):
            raise RuntimeError(
                "Invalid simulated execution state"
            )

        return result
