#!/usr/bin/env python3
"""Stage 7 isolated SQLite recovery lifecycle rehearsal.

TEST ONLY. No real recovery subprocess or Meteobridge requests.
"""

import tempfile
from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_recovery_stage7_trusted_handoff import (
    prepare_trusted_handoff,
)
from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_production_snapshot import capture
from sqlite_v3_recovery_stage7_reconcile_coordinator import (
    reconcile,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    finalise_with_lease,
)


def rehearse(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    lock_path,
    simulated_insertions,
):
    """Exercise the verified lifecycle on temporary databases."""

    if not callable(simulated_insertions):
        raise ValueError("Test insertion callback required")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    lock_path = Path(lock_path).resolve()
    temporary_root = Path(tempfile.gettempdir()).resolve()

    for path in (weather, checkpoints, lock_path):
        if temporary_root not in path.parents:
            raise RuntimeError(
                "Test lifecycle requires temporary database paths"
            )

    with execution_lock(lock_path) as lease:
        trusted = prepare_trusted_handoff(
            weather,
            checkpoints,
            checkpoint_id,
        )

        preparation = trusted["preparation"]
        handoff = trusted["handoff"]
        eligibility = preparation["eligibility"]

        if (
            trusted["execution_enabled"] is not False
            or handoff["execution_enabled"] is not False
        ):
            raise RuntimeError("Recovery execution prohibited")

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

        # TEST ONLY: callback inserts simulated SQLite observations.
        # Any failure leaves RUNNING/STARTED for reconciliation.
        batch_id = simulated_insertions(
            weather,
            eligibility,
            snapshot,
        )

        if (
            not isinstance(batch_id, int)
            or isinstance(batch_id, bool)
            or batch_id <= snapshot["starting_batch"]
        ):
            raise RuntimeError("Invalid simulated recovery batch")

        lease.require_active()

        decision, reason = reconcile(
            weather,
            checkpoints,
            checkpoint_id,
        )

        if decision != "VERIFIED":
            raise RuntimeError(
                "Recovery requires reconciliation: " + decision
            )

        lease.require_active()

        finalised = finalise_with_lease(
            weather,
            checkpoints,
            checkpoint_id,
            snapshot["attempt_id"],
            batch_id,
            lease,
            lock_path,
        )

        lease.require_active()

        return {
            "checkpoint_id": checkpoint_id,
            "attempt_id": snapshot["attempt_id"],
            "batch_id": batch_id,
            "snapshot_count": len(snapshot["missing"]),
            "status": finalised["status"],
            "remaining": finalised["remaining"],
            "recovery_inserted": finalised["recovery_inserted"],
            "mode": "ISOLATED_SQLITE_TEST",
            "real_recovery_executed": False,
        }
