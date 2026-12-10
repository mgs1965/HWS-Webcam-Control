#!/usr/bin/env python3
"""Stage 8 production recovery coordinator.

Initial validation-only implementation.
Production execution remains disabled.
"""

from pathlib import Path

from sqlite_v3_recovery_production_controller import (
    preflight,
)

from sqlite_v3_recovery_production_execute import (
    prepare_handoff,
)

from sqlite_v3_recovery_production_lock import (
    controller_lock,
)

EXECUTION_ENABLED = False

PRODUCTION_WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

PRODUCTION_CHECKPOINTS = Path(
    "/mnt/weathercam/data/hws_recovery_checkpoints.db"
)


def prepare_stage8(checkpoint_id):
    """Validate production recovery readiness without writes."""

    if EXECUTION_ENABLED:
        raise RuntimeError(
            "Production execution unexpectedly enabled"
        )

    if not isinstance(checkpoint_id, int) or isinstance(
        checkpoint_id, bool
    ) or checkpoint_id <= 0:
        raise ValueError("Invalid checkpoint ID")

    with controller_lock():
        station, sensor, hour, missing = preflight(
            checkpoint_id
        )

        handoff = prepare_handoff(checkpoint_id)

        if handoff["execution_enabled"] is not False:
            raise RuntimeError("Unsafe production handoff")

        if handoff["station"] != station:
            raise RuntimeError("Station mismatch")

        if handoff["sensor"] != sensor:
            raise RuntimeError("Sensor mismatch")

        if handoff["hour"] != hour:
            raise RuntimeError("Recovery hour mismatch")

        if handoff["missing"] != missing:
            raise RuntimeError("Missing-count mismatch")

        if "--commit" in handoff["command"]:
            raise RuntimeError("Unexpected committed recovery")

        return {
            "checkpoint_id": checkpoint_id,
            "station": station,
            "sensor": sensor,
            "hour": hour,
            "missing": missing,
            "execution_enabled": False,
            "mode": "STAGE8_VALIDATION_ONLY",
        }


def prepare_stage8_clone(checkpoint_id=1, config=None):
    """Validate the Stage 8 production clone without writes."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Production execution prohibited")

    from sqlite_v3_recovery_stage8_clone_adapter import (
        prepare_clone,
    )

    result = prepare_clone(checkpoint_id, config)

    if result["execution_enabled"] is not False:
        raise RuntimeError("Unsafe clone handoff")

    if (
        result["station"] != 0
        or result["sensor"] != "th0temp"
        or result["missing"] != 1
    ):
        raise RuntimeError("Unexpected clone checkpoint")

    return {
        "checkpoint_id": result["checkpoint_id"],
        "station": result["station"],
        "sensor": result["sensor"],
        "hour": result["hour"],
        "missing": result["missing"],
        "execution_enabled": False,
        "mode": "STAGE8_INTEGRATED_CLONE_VALIDATION",
    }
