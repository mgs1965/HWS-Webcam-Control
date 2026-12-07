#!/usr/bin/env python3
"""Production recovery transition decisions.

Pure calculations only. No database or network access.
"""

from datetime import datetime, timedelta, timezone
from sqlite_v3_recovery_transitions import (
    Decision,
    MAX_ATTEMPTS,
    BACKOFF_MINUTES,
)


def decide_production(
    before,
    after,
    attempts,
    recovery_inserted,
    other_inserted,
    other_verified=False,
    now=None,
):
    """Calculate production recovery outcome.

    recovery_inserted: Verified recovery batch insertions.
    other_inserted: Independently inserted observations.
    """

    values = (
        before,
        after,
        attempts,
        recovery_inserted,
        other_inserted,
    )

    if not all(
        isinstance(x, int) and not isinstance(x, bool)
        for x in values
    ):
        raise ValueError("Integer counts required")

    if not 0 <= after <= before <= 60:
        raise ValueError("Invalid missing counts")

    if not 1 <= attempts <= MAX_ATTEMPTS:
        raise ValueError("Invalid attempt count")

    if recovery_inserted < 0 or other_inserted < 0:
        raise ValueError("Negative insertion count")

    if before != recovery_inserted + other_inserted + after:
        raise ValueError("Recovery accounting mismatch")

    if other_inserted and not other_verified:
        raise ValueError(
            "Independent insertions require verification"
        )

    now = now or datetime.now(timezone.utc)

    if now.tzinfo is None:
        raise ValueError("Timezone-aware UTC required")

    now = now.astimezone(timezone.utc)

    if after == 0:
        return Decision(
            "COMPLETE",
            0,
            recovery_inserted,
            False,
            None,
        )

    if attempts >= MAX_ATTEMPTS:
        return Decision(
            "FAILED",
            after,
            recovery_inserted,
            True,
            None,
        )

    retry_at = (
        now + timedelta(
            minutes=BACKOFF_MINUTES[attempts - 1]
        )
    ).isoformat()

    return Decision(
        "PARTIAL",
        after,
        recovery_inserted,
        False,
        retry_at,
    )
