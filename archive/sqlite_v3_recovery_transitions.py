#!/usr/bin/env python3
"""Pure recovery checkpoint transition decisions."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = (2, 4, 8, 16)


@dataclass(frozen=True)
class Decision:
    status: str
    remaining: int
    inserted: int
    terminal: bool
    retry_at: str | None


def decide(
    before,
    after,
    attempts,
    audit_inserted,
    now=None,
):
    """Calculate a verified recovery outcome.

    Does not access SQLite or Meteobridge.
    """

    if not all(
        isinstance(x, int) and not isinstance(x, bool)
        for x in (
            before, after, attempts, audit_inserted
        )
    ):
        raise ValueError("Integer counts required")

    if not 0 <= after <= before <= 60:
        raise ValueError("Invalid missing counts")

    if not 1 <= attempts <= MAX_ATTEMPTS:
        raise ValueError("Invalid attempt count")

    inserted = before - after

    if audit_inserted != inserted:
        raise ValueError(
            "Recovery audit insertion mismatch"
        )

    now = now or datetime.now(timezone.utc)

    if now.tzinfo is None:
        raise ValueError("Timezone-aware UTC required")

    now = now.astimezone(timezone.utc)

    if after == 0:
        return Decision(
            "COMPLETE", 0, inserted, False, None
        )

    if attempts >= MAX_ATTEMPTS:
        return Decision(
            "FAILED", after, inserted, True, None
        )

    delay = BACKOFF_MINUTES[attempts - 1]

    retry_at = (
        now + timedelta(minutes=delay)
    ).isoformat()

    return Decision(
        "PARTIAL",
        after,
        inserted,
        False,
        retry_at,
    )
