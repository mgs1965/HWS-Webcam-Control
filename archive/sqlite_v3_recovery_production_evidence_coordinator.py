#!/usr/bin/env python3
"""Stage 7 trusted recovery evidence coordinator.

Read-only verification and transition calculation.
No recovery execution or checkpoint finalisation.
"""

from pathlib import Path

from sqlite_v3_recovery_production_verify_insertions import (
    verify as verify_insertions,
)
from sqlite_v3_recovery_production_evidence import (
    validate_evidence,
)

PRODUCTION_WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

PRODUCTION_CHECKPOINTS = Path(
    "/mnt/weathercam/data/hws_recovery_checkpoints.db"
)


def assess(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    attempt_id,
    recovery_batch_id,
    before,
    attempts,
):
    """Verify provenance and calculate a proposed transition."""

    weather_path = Path(weather_path).resolve()
    checkpoint_path = Path(checkpoint_path).resolve()

    def same_database(first, second):
        if first == second:
            return True

        if first.exists() and second.exists():
            return first.samefile(second)

        return False

    protected = (
        PRODUCTION_WEATHER.resolve(),
        PRODUCTION_CHECKPOINTS.resolve(),
    )

    for candidate in (weather_path, checkpoint_path):
        if any(
            same_database(candidate, production)
            for production in protected
        ):
            raise RuntimeError(
                "Production database prohibited"
            )

    if same_database(weather_path, checkpoint_path):
        raise RuntimeError(
            "Weather and checkpoint databases must differ"
        )

    evidence = verify_insertions(
        weather_path,
        checkpoint_path,
        attempt_id,
        recovery_batch_id,
    )

    decision = validate_evidence(
        evidence,
        checkpoint_id=checkpoint_id,
        attempt_id=attempt_id,
        before=before,
        attempts=attempts,
    )

    return {
        "evidence": evidence,
        "decision": decision,
        "execution_enabled": False,
    }
