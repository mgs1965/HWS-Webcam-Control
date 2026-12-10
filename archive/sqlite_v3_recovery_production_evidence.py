#!/usr/bin/env python3
"""Stage 7 production recovery evidence validation.

Pure calculations only.
No database writes, subprocesses or network requests.
"""

from sqlite_v3_recovery_production_transitions import (
    decide_production,
)


def validate_evidence(
    evidence,
    checkpoint_id,
    attempt_id,
    before,
    attempts,
):
    """Validate provenance counts and calculate a proposed transition."""

    if not isinstance(evidence, dict):
        raise ValueError("Evidence must be a dictionary")

    values = (
        checkpoint_id,
        attempt_id,
        before,
        attempts,
    )

    if not all(
        isinstance(value, int) and not isinstance(value, bool)
        for value in values
    ):
        raise ValueError("Integer identifiers and counts required")

    if checkpoint_id <= 0 or attempt_id <= 0:
        raise ValueError("Invalid checkpoint or attempt ID")

    required = (
        "checkpoint_id",
        "attempt_id",
        "recovery_inserted",
        "other_inserted",
        "remaining_missing",
        "snapshot_count",
    )

    if any(key not in evidence for key in required):
        raise ValueError("Incomplete recovery evidence")

    if not all(
        isinstance(evidence[key], int)
        and not isinstance(evidence[key], bool)
        for key in required
    ):
        raise ValueError("Invalid evidence value")

    if evidence["checkpoint_id"] != checkpoint_id:
        raise ValueError("Checkpoint identity mismatch")

    if evidence["attempt_id"] != attempt_id:
        raise ValueError("Attempt identity mismatch")

    if evidence["snapshot_count"] != before:
        raise ValueError("Snapshot count mismatch")

    recovery = evidence["recovery_inserted"]
    other = evidence["other_inserted"]
    after = evidence["remaining_missing"]

    decision = decide_production(
        before=before,
        after=after,
        attempts=attempts,
        recovery_inserted=recovery,
        other_inserted=other,
        other_verified=True,
    )

    return decision
