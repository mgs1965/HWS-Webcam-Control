#!/usr/bin/env python3
"""Stage 7 clone execution integration.

Mocked subprocess only.
No real Meteobridge requests.
"""

import tempfile
from pathlib import Path

from sqlite_v3_recovery_stage7_clone_preflight import (
    check_clone,
)
from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_production_snapshot import capture
from sqlite_v3_recovery_stage7_clone_executor import (
    execute_clone,
)

REAL_EXECUTION_ENABLED = False


def run_mocked_clone(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    lock_path,
    runner,
):
    """Register an isolated clone attempt and simulate execution."""

    if REAL_EXECUTION_ENABLED:
        raise RuntimeError("Real recovery execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    weather = Path(weather_path).resolve()
    checkpoints = Path(checkpoint_path).resolve()
    lock = Path(lock_path).resolve()

    temporary_root = Path(tempfile.gettempdir()).resolve()

    for path in (weather, checkpoints, lock):
        if temporary_root not in path.parents:
            raise RuntimeError(
                "Mocked execution requires temporary test paths"
            )

    with execution_lock(lock) as lease:
        preflight = check_clone(
            weather,
            checkpoints,
            checkpoint_id,
        )

        eligibility = preflight["eligibility"]

        if preflight["execution_enabled"] is not False:
            raise RuntimeError("Unsafe clone preflight")

        snapshot = capture(
            weather_path=weather,
            checkpoint_path=checkpoints,
            checkpoint_id=checkpoint_id,
            station=eligibility["station"],
            code=eligibility["sensor"],
            hour=eligibility["hour"],
            expected_missing=eligibility["missing"],
        )

        lease.require_active()

        outcome = execute_clone(
            weather,
            checkpoints,
            eligibility["sensor"],
            eligibility["hour"],
            lease,
            lock,
            runner=runner,
        )

        lease.require_active()

        return {
            "checkpoint_id": checkpoint_id,
            "attempt_id": snapshot["attempt_id"],
            "attempt_number": snapshot["attempt_number"],
            "snapshot_count": len(snapshot["missing"]),
            "status": outcome["status"],
            "execution_enabled": False,
            "mode": "CLONE_MOCKED_EXECUTION",
        }
