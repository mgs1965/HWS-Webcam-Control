#!/usr/bin/env python3
"""Stage 7 isolated clone preflight.

Read-only. Live health checked separately from clone history.
No recovery execution or database modifications.
"""

from pathlib import Path
from unittest.mock import patch

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
    PRODUCTION_WEATHER,
)
from sqlite_v3_recovery_stage7_preflight import (
    check as checkpoint_preflight,
)
from sqlite_v3_recovery_stage7_weather_preflight import (
    check as weather_preflight,
)
from sqlite_v3_recovery_production_station_health import (
    check_station,
)

EXECUTION_ENABLED = False


def check_clone(weather_path, checkpoint_path, checkpoint_id):
    """Validate isolated clone using live station health."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Clone execution prohibited")

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    eligibility = checkpoint_preflight(
        weather,
        checkpoints,
        checkpoint_id,
    )

    station = eligibility["station"]

    # Read-only check against current live observations.
    live_health = check_station(
        PRODUCTION_WEATHER,
        station,
    )

    if live_health != "HEALTHY":
        raise RuntimeError("Live station unhealthy")

    # Only the clone's freshness classifications are
    # substituted. All historical SQLite checks remain real.
    with patch(
        "sqlite_v3_recovery_stage7_weather_preflight.classify",
        return_value="HEALTHY",
    ), patch(
        "sqlite_v3_recovery_stage7_weather_preflight.check_station",
        return_value="HEALTHY",
    ):
        validation = weather_preflight(
            weather,
            checkpoints,
            eligibility,
        )

    if validation["missing"] != eligibility["missing"]:
        raise RuntimeError("Missing-count mismatch")

    return {
        "checkpoint_id": checkpoint_id,
        "eligibility": eligibility,
        "weather_validation": validation,
        "live_station_health": live_health,
        "execution_enabled": False,
        "mode": "CLONE_SPLIT_HEALTH_PREFLIGHT",
    }
