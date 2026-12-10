#!/usr/bin/env python3
"""Stage 7 controlled clone recovery finalisation.

Initial read-only verification boundary.
Checkpoint finalisation is deliberately disabled.
"""

import sqlite3

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_recovery_production_evidence_coordinator import (
    assess,
)

FINALISATION_ENABLED = False


def prepare_finalisation(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    recovery_batch_id,
):
    """Verify an unfinished clone attempt before finalisation."""

    if FINALISATION_ENABLED:
        raise RuntimeError(
            "Unexpected finalisation enablement"
        )

    for name, value in (
        ("checkpoint", checkpoint_id),
        ("attempt", attempt_id),
        ("batch", recovery_batch_id),
    ):
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value <= 0
        ):
            raise ValueError(f"Invalid {name} identifier")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    with sqlite3.connect(
        f"{checkpoints.as_uri()}?mode=ro",
        uri=True,
    ) as db:
        row = db.execute("""
            SELECT
                c.status,
                c.remaining_missing,
                c.attempt_count,
                a.status,
                a.attempt_number,
                a.starting_batch_id,
                a.recovery_batch_id
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
            WHERE c.id=?
              AND a.id=?
        """, (
            checkpoint_id,
            attempt_id,
        )).fetchone()

    if row is None:
        raise RuntimeError(
            "Checkpoint attempt identity mismatch"
        )

    (
        checkpoint_status,
        before,
        attempts,
        attempt_status,
        attempt_number,
        starting_batch,
        existing_batch,
    ) = row

    if checkpoint_status != "RUNNING":
        raise RuntimeError("Checkpoint not RUNNING")

    if attempt_status != "STARTED":
        raise RuntimeError("Attempt not STARTED")

    if attempt_number != attempts:
        raise RuntimeError("Attempt number mismatch")

    if existing_batch is not None:
        raise RuntimeError("Attempt already finalised")

    if recovery_batch_id <= starting_batch:
        raise RuntimeError(
            "Recovery batch precedes attempt"
        )

    assessment = assess(
        weather_path=weather,
        checkpoint_path=checkpoints,
        checkpoint_id=checkpoint_id,
        attempt_id=attempt_id,
        recovery_batch_id=recovery_batch_id,
        before=before,
        attempts=attempts,
    )

    if assessment["execution_enabled"] is not False:
        raise RuntimeError(
            "Unsafe verification result"
        )

    return {
        "checkpoint_id": checkpoint_id,
        "attempt_id": attempt_id,
        "recovery_batch_id": recovery_batch_id,
        "before": before,
        "evidence": assessment["evidence"],
        "decision": assessment["decision"],
        "finalisation_enabled": False,
        "mode": "CLONE_FINALISATION_PREVIEW",
    }



def _finalise_under_lock(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    recovery_batch_id,
    lease,
    lock_path,
):
    """Finalise an isolated clone while holding the Stage 7 lock."""

    from sqlite_v3_recovery_production_finalise import (
        finalise_production,
    )

    if FINALISATION_ENABLED:
        raise RuntimeError("Unexpected finalisation enablement")

    validate_lock_lease(lease, lock_path)


    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    # Read-only provenance verification.
    preview = prepare_finalisation(
        weather,
        checkpoints,
        checkpoint_id,
        attempt_id,
        recovery_batch_id,
    )

    evidence = preview["evidence"]
    proposed = preview["decision"]

    if preview["finalisation_enabled"] is not False:
        raise RuntimeError("Unsafe finalisation preview")

    with sqlite3.connect(str(checkpoints)) as cp:
        cp.execute("PRAGMA foreign_keys=ON")
        cp.execute("BEGIN IMMEDIATE")

        try:
            # Recheck checkpoint and attempt identity under
            # the write transaction before finalisation.
            row = cp.execute("""
                SELECT c.status,c.remaining_missing,
                       c.attempt_count,a.status,
                       a.attempt_number,a.starting_batch_id,
                       a.recovery_batch_id
                FROM recovery_checkpoint c
                JOIN recovery_attempt a
                  ON a.checkpoint_id=c.id
                WHERE c.id=? AND a.id=?
            """, (
                checkpoint_id,
                attempt_id,
            )).fetchone()

            if row is None:
                raise RuntimeError(
                    "Checkpoint attempt disappeared"
                )

            (
                checkpoint_status,
                before,
                attempts,
                attempt_status,
                attempt_number,
                starting_batch,
                existing_batch,
            ) = row

            if checkpoint_status != "RUNNING":
                raise RuntimeError("Checkpoint state changed")

            if attempt_status != "STARTED":
                raise RuntimeError("Attempt state changed")

            if attempt_number != attempts:
                raise RuntimeError("Attempt number changed")

            if existing_batch is not None:
                raise RuntimeError("Attempt already finalised")

            if recovery_batch_id <= starting_batch:
                raise RuntimeError("Batch boundary changed")

            if before != preview["before"]:
                raise RuntimeError("Missing count changed")

            decision = finalise_production(
                cp,
                checkpoint_id=checkpoint_id,
                attempt_id=attempt_id,
                batch_id=recovery_batch_id,
                before=before,
                after=evidence["remaining_missing"],
                recovery_inserted=evidence["recovery_inserted"],
                other_inserted=evidence["other_inserted"],
                other_verified=True,
            )

            if (
                decision.status != proposed.status
                or decision.remaining != proposed.remaining
                or decision.inserted != proposed.inserted
            ):
                raise RuntimeError(
                    "Finalisation decision changed"
                )

            cp.commit()

        except BaseException:
            cp.rollback()
            raise

    return {
        "checkpoint_id": checkpoint_id,
        "attempt_id": attempt_id,
        "recovery_batch_id": recovery_batch_id,
        "status": decision.status,
        "remaining": decision.remaining,
        "recovery_inserted": decision.inserted,
        "mode": "CLONE_VERIFIED_FINALISATION",
    }


def finalise_clone(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    recovery_batch_id,
    lock_path,
):
    """Standalone clone finalisation with exclusive locking."""

    from sqlite_v3_recovery_stage7_lock import execution_lock

    if lock_path is None:
        raise ValueError("Explicit clone lock required")

    with execution_lock(lock_path) as lease:
        return _finalise_under_lock(
            weather_path,
            checkpoint_path,
            checkpoint_id,
            attempt_id,
            recovery_batch_id,
            lease,
            lock_path,
        )


def finalise_with_lease(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    recovery_batch_id,
    lease,
    lock_path,
):
    """Worker-controlled finalisation under an existing lock."""

    validate_lock_lease(lease, lock_path)

    return _finalise_under_lock(
        weather_path,
        checkpoint_path,
        checkpoint_id,
        attempt_id,
        recovery_batch_id,
        lease,
        lock_path,
    )


def validate_lock_lease(lease, expected_lock_path):
    """Validate an active Stage 7 lock lease."""

    from pathlib import Path
    from sqlite_v3_recovery_stage7_lock import LockLease

    if not isinstance(lease, LockLease):
        raise ValueError("Valid Stage 7 lock lease required")

    lease.require_active()

    expected = Path(expected_lock_path).resolve()

    if lease.path != expected:
        raise RuntimeError("Stage 7 lock identity mismatch")

    return True
