#!/usr/bin/env python3
"""Stage 7 clone-only recovery command preparation.

No subprocess execution, database writes or network requests.
"""

import sys
from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)

RECOVERY_ENGINE = Path(
    "/mnt/weathercam/HWS-Webcam-Control/"
    "recover_live_meteobridge_minutes_v2.py"
)


def build_handoff(preparation):
    """Construct a non-executing recovery command."""

    if not isinstance(preparation, dict):
        raise ValueError("Invalid preparation")

    if preparation.get("execution_enabled") is not False:
        raise RuntimeError("Execution-disabled preparation required")

    if preparation.get("mode") != "CLONE_ONLY_PREPARATION":
        raise RuntimeError("Invalid preparation mode")

    weather, checkpoints = validate_paths(
        preparation["weather"],
        preparation["checkpoints"],
    )

    eligibility = preparation["eligibility"]
    validation = preparation["weather_validation"]

    if eligibility.get("execution_enabled") is not False:
        raise RuntimeError("Checkpoint execution not disabled")

    if validation.get("execution_enabled") is not False:
        raise RuntimeError("Weather execution not disabled")

    if validation["missing"] != eligibility["missing"]:
        raise RuntimeError("Missing-count mismatch")

    if validation["collector_health"] != "HEALTHY":
        raise RuntimeError("Collector unhealthy")

    if validation["station_health"] != "HEALTHY":
        raise RuntimeError("Station unhealthy")

    checkpoint_id = preparation["checkpoint_id"]
    hour = eligibility["hour"]
    code = eligibility["sensor"]

    if eligibility["checkpoint_id"] != checkpoint_id:
        raise RuntimeError("Checkpoint identity mismatch")

    if (
        not isinstance(hour, int)
        or isinstance(hour, bool)
        or hour < 0
        or hour % 3600
    ):
        raise ValueError("Invalid recovery hour")

    if not isinstance(code, str) or not code:
        raise ValueError("Invalid sensor code")

    if not RECOVERY_ENGINE.is_file():
        raise RuntimeError("Recovery engine missing")

    command = [
        sys.executable,
        str(RECOVERY_ENGINE),
        "--db", str(weather),
        "--start", str(hour),
        "--end", str(hour + 3540),
        "--only", code,
    ]

    if "--commit" in command:
        raise RuntimeError("Unsafe recovery command")

    return {
        "checkpoint_id": checkpoint_id,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "command": command,
        "execution_enabled": False,
        "mode": "CLONE_ONLY_HANDOFF",
    }
