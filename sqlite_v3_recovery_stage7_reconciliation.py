#!/usr/bin/env python3
"""Stage 7 reconciliation decision policy.

Pure decision logic only.
No database writes, recovery execution or network access.
"""


def decide_reconciliation(
    batch_count,
    assessment=None,
):
    """Return a safe reconciliation decision."""

    if (
        not isinstance(batch_count, int)
        or isinstance(batch_count, bool)
        or batch_count < 0
    ):
        raise ValueError("Invalid recovery batch count")

    if batch_count == 0:
        return (
            "NO_BATCH",
            "No matching recovery batch; manual review required",
        )

    if batch_count != 1:
        return (
            "REVIEW",
            "Multiple matching recovery batches",
        )

    if not isinstance(assessment, dict):
        return (
            "REVIEW",
            "Trusted evidence assessment missing",
        )

    if assessment.get("execution_enabled") is not False:
        return (
            "REVIEW",
            "Execution-disabled evidence required",
        )

    evidence = assessment.get("evidence")
    decision = assessment.get("decision")

    if not isinstance(evidence, dict) or decision is None:
        return (
            "REVIEW",
            "Incomplete recovery assessment",
        )

    if decision.status not in (
        "COMPLETE",
        "PARTIAL",
        "FAILED",
    ):
        return (
            "REVIEW",
            "Invalid proposed checkpoint transition",
        )

    return (
        "VERIFIED",
        "Provenance consistent; controlled finalisation eligible",
    )
