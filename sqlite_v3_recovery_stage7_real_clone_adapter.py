#!/usr/bin/env python3
"""Stage 7 controlled Meteobridge clone execution adapter.

Initial fail-closed implementation.
Real recovery execution is disabled.
"""

from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

REAL_CLONE_EXECUTION_ENABLED = False

ROOT = Path("/mnt/weathercam/HWS-Webcam-Control")

APPROVED_CLONE = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "hws-stage7-davis-9e3a4iuu/weather.db"
)

APPROVED_CHECKPOINTS = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "hws-stage7-davis-9e3a4iuu/checkpoints.db"
)

APPROVED_ENGINE = ROOT / "recover_live_meteobridge_minutes_v2.py"

APPROVED_SENSOR = "th0temp"
APPROVED_HOUR = 1796263200


def prepare_real_clone(
    weather_path,
    checkpoint_path,
    sensor,
    hour,
    lease,
    lock_path,
):
    """Validate the exact approved clone execution identity."""

    if REAL_CLONE_EXECUTION_ENABLED:
        raise RuntimeError(
            "Real clone execution unexpectedly enabled"
        )

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    validate_lock_lease(lease, lock_path)

    if weather != APPROVED_CLONE.resolve():
        raise RuntimeError("Unapproved weather clone")

    if checkpoints != APPROVED_CHECKPOINTS.resolve():
        raise RuntimeError("Unapproved checkpoint clone")

    if sensor != APPROVED_SENSOR:
        raise RuntimeError("Unapproved recovery sensor")

    if hour != APPROVED_HOUR:
        raise RuntimeError("Unapproved recovery hour")

    if not APPROVED_ENGINE.is_file():
        raise RuntimeError("Approved recovery engine missing")

    command = [
        "python3",
        str(APPROVED_ENGINE),
        "--db", str(weather),
        "--start", str(hour),
        "--end", str(hour + 3540),
        "--only", sensor,
        "--commit",
        "--delay", "2",
    ]

    return {
        "command": command,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "sensor": sensor,
        "hour": hour,
        "timeout_seconds": 120,
        "execution_enabled": False,
        "mode": "REAL_CLONE_EXECUTION_DISABLED",
    }
