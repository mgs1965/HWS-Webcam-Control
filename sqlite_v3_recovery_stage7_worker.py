#!/usr/bin/env python3
"""Stage 7 controlled clone recovery worker.

Initial fail-closed implementation.
No real subprocess execution or database writes.
"""

from pathlib import Path

from sqlite_v3_recovery_stage7_trusted_handoff import (
    prepare_trusted_handoff,
)
from sqlite_v3_recovery_stage7_lock import (
    execution_lock,
)
from sqlite_v3_recovery_stage7_execution_simulator import (
    simulate,
)

EXECUTION_ENABLED = False


def run(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    simulated_outcome=None,
    lock_path=None,
):
    """Prepare and simulate a clone recovery under exclusive lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError(
            "Stage 7 execution unexpectedly enabled"
        )

    if simulated_outcome is None:
        raise RuntimeError(
            "Real recovery execution is prohibited"
        )

    if lock_path is None:
        raise ValueError(
            "Explicit clone lock path required"
        )

    lock_path = Path(lock_path)

    with execution_lock(lock_path):

        trusted = prepare_trusted_handoff(
            weather_path,
            checkpoint_path,
            checkpoint_id,
        )

        handoff = trusted["handoff"]

        if trusted["execution_enabled"] is not False:
            raise RuntimeError(
                "Trusted preparation enabled execution"
            )

        if handoff["execution_enabled"] is not False:
            raise RuntimeError(
                "Handoff enabled execution"
            )

        result = simulate(
            handoff,
            simulated_outcome,
        )

        if result["status"] not in (
            "VERIFY_REQUIRED",
            "RECONCILIATION_REQUIRED",
        ):
            raise RuntimeError(
                "Unexpected execution outcome"
            )

        return {
            "checkpoint_id": checkpoint_id,
            "status": result["status"],
            "reason": result["reason"],
            "execution_enabled": False,
            "mode": "CLONE_ONLY_SIMULATION",
        }


def run_atomic_simulation(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    simulated_outcome,
    lock_path,
):
    """Register a clone attempt and simulate recovery under one lock.

    Clone checkpoint writes only.
    No recovery subprocess or Meteobridge requests.
    """

    from sqlite_v3_recovery_production_snapshot import capture

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    if not isinstance(simulated_outcome, dict):
        raise ValueError("Simulated outcome required")

    if lock_path is None:
        raise ValueError("Explicit clone lock required")

    with execution_lock(Path(lock_path)):

        trusted = prepare_trusted_handoff(
            weather_path,
            checkpoint_path,
            checkpoint_id,
        )

        preparation = trusted["preparation"]
        handoff = trusted["handoff"]
        eligibility = preparation["eligibility"]

        if trusted["execution_enabled"] is not False:
            raise RuntimeError("Execution unexpectedly enabled")

        if handoff["execution_enabled"] is not False:
            raise RuntimeError("Unsafe recovery handoff")

        # Validate the supplied outcome before changing checkpoints.
        kind = simulated_outcome.get("kind")

        if kind not in (
            "SUCCESS",
            "FAILURE",
            "TIMEOUT",
            "INTERRUPTED",
        ):
            raise ValueError("Invalid simulated outcome")

        # The simulator validates the complete outcome contract.
        preliminary = simulate(handoff, simulated_outcome)

        snapshot = capture(
            weather_path=handoff["weather"],
            checkpoint_path=handoff["checkpoints"],
            checkpoint_id=checkpoint_id,
            station=eligibility["station"],
            code=eligibility["sensor"],
            hour=eligibility["hour"],
            expected_missing=eligibility["missing"],
        )

        # No real recovery occurs. Preserve RUNNING/STARTED.
        return {
            "checkpoint_id": checkpoint_id,
            "attempt_id": snapshot["attempt_id"],
            "attempt_number": snapshot["attempt_number"],
            "snapshot_count": len(snapshot["missing"]),
            "status": preliminary["status"],
            "execution_enabled": False,
            "mode": "CLONE_ATOMIC_SIMULATION",
        }


# Stage 7 controlled orchestration remains disabled.
CONTROLLED_CLONE_ENABLED = False


def run_controlled_clone(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    lock_path,
    recovery_callback=None,
):
    """Controlled clone recovery orchestration.

    Initial fail-closed implementation.
    No callback execution or database modifications.
    """

    if EXECUTION_ENABLED:
        raise RuntimeError(
            "Production execution must remain disabled"
        )

    if CONTROLLED_CLONE_ENABLED:
        raise RuntimeError(
            "Controlled clone execution not authorised"
        )

    if recovery_callback is not None:
        raise RuntimeError(
            "Recovery callback execution prohibited"
        )

    if lock_path is None:
        raise ValueError(
            "Explicit clone lock required"
        )

    # Hold the lock throughout fresh preparation.
    with execution_lock(Path(lock_path)) as lease:
        trusted = prepare_trusted_handoff(
            weather_path,
            checkpoint_path,
            checkpoint_id,
        )

        preparation = trusted["preparation"]
        handoff = trusted["handoff"]

        lease.require_active()

        if trusted["execution_enabled"] is not False:
            raise RuntimeError("Unsafe trusted preparation")

        if handoff["execution_enabled"] is not False:
            raise RuntimeError("Unsafe recovery handoff")

        return {
            "checkpoint_id": checkpoint_id,
            "weather": handoff["weather"],
            "checkpoints": handoff["checkpoints"],
            "eligibility": preparation["eligibility"],
            "weather_validation": preparation["weather_validation"],
            "execution_enabled": False,
            "controlled_clone_enabled": False,
            "mode": "CLONE_ORCHESTRATION_DISABLED",
        }


def run_continuous_atomic_simulation(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    simulated_outcome,
    lock_path,
):
    """Run a clone-only atomic simulation under one lock.

    No real recovery subprocess or Meteobridge requests.
    Checkpoint writes are restricted to isolated test databases.
    """

    import tempfile
    from pathlib import Path

    from sqlite_v3_recovery_production_snapshot import capture
    from sqlite_v3_recovery_stage7_execution_coordinator import (
        validate_paths,
    )

    if EXECUTION_ENABLED or CONTROLLED_CLONE_ENABLED:
        raise RuntimeError("Recovery execution prohibited")

    if not isinstance(simulated_outcome, dict):
        raise ValueError("Simulated outcome required")

    if lock_path is None:
        raise ValueError("Explicit clone lock required")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    # This development operation is restricted to the
    # system temporary directory.
    temporary_root = Path(tempfile.gettempdir()).resolve()

    for candidate in (weather, checkpoints, Path(lock_path).resolve()):
        if temporary_root not in candidate.parents:
            raise RuntimeError(
                "Atomic simulation requires temporary test paths"
            )

    with execution_lock(Path(lock_path)) as lease:

        trusted = prepare_trusted_handoff(
            weather,
            checkpoints,
            checkpoint_id,
        )

        preparation = trusted["preparation"]
        handoff = trusted["handoff"]
        eligibility = preparation["eligibility"]

        if trusted["execution_enabled"] is not False:
            raise RuntimeError("Unsafe trusted preparation")

        if handoff["execution_enabled"] is not False:
            raise RuntimeError("Unsafe recovery handoff")

        # Validate the simulated result before checkpoint writes.
        outcome = simulate(handoff, simulated_outcome)

        lease.require_active()

        snapshot = capture(
            weather_path=handoff["weather"],
            checkpoint_path=handoff["checkpoints"],
            checkpoint_id=checkpoint_id,
            station=eligibility["station"],
            code=eligibility["sensor"],
            hour=eligibility["hour"],
            expected_missing=eligibility["missing"],
        )

        lease.require_active()

        # No recovery observations are inserted.
        # The attempt remains unfinished for reconciliation.
        return {
            "checkpoint_id": checkpoint_id,
            "attempt_id": snapshot["attempt_id"],
            "attempt_number": snapshot["attempt_number"],
            "snapshot_count": len(snapshot["missing"]),
            "status": outcome["status"],
            "execution_enabled": False,
            "mode": "CLONE_CONTINUOUS_ATOMIC_SIMULATION",
        }
