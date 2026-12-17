"""Offline decision contract; never opens a database or authorizes a write."""

from .meteobridge_history import HistoryCheck
from .pilot_report import poll_times_cover_minute


def review_estimate(minute, poll_times, *, enabled, existing_row, pending_raw,
                    backfill_eligible, sensor_hour_queried, history: HistoryCheck,
                    independently_fresh, verified_staging=False):
    """Return the first blocker or a review-only outcome.

    Verified staging is sufficient for an estimate, not proof of sensor
    freshness. Known stale readings still cannot be used.
    """
    gates = (
        (enabled is True, 'disabled'),
        (existing_row is False, 'preserve_existing'),
        (pending_raw is False, 'live_raw_pending_or_unknown'),
        (backfill_eligible is True, 'backfill_not_yet_eligible'),
        (sensor_hour_queried is True, 'backfill_query_unconfirmed'),
        (history == HistoryCheck('review_gap', 'explicit_missing_value'), 'history_not_confirmed_missing'),
    )
    for passed, reason in gates:
        if not passed:
            return reason
    if not poll_times_cover_minute(minute, poll_times):
        return 'insufficient_poll_coverage'
    if independently_fresh is False:
        return 'stale_source'
    return 'review_only' if verified_staging is True or independently_fresh is True else 'freshness_unverified'
