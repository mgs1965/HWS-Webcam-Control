#!/usr/bin/env python3
"""Stage 7 controlled clone recovery execution boundary.

Initial implementation: mocked execution only.
No real subprocess or Meteobridge requests.
"""

from pathlib import Path

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

REAL_EXECUTION_ENABLED = False


def execute_clone(
    weather_path,
    checkpoint_path,
    sensor,
    hour,
    lease,
    lock_path,
    runner=None,
):
    """Validate clone execution and invoke a test-only runner."""

    if REAL_EXECUTION_ENABLED:
        raise RuntimeError(
            "Real clone execution not authorised"
        )

    if runner is None:
        raise RuntimeError(
            "Recovery subprocess execution prohibited"
        )

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    validate_lock_lease(lease, lock_path)

    if not isinstance(sensor, str) or not sensor:
        raise ValueError("Invalid recovery sensor")

    if (
        not isinstance(hour, int)
        or isinstance(hour, bool)
        or hour < 0
        or hour % 3600
    ):
        raise ValueError("Invalid recovery hour")

    engine = Path(
        "/mnt/weathercam/HWS-Webcam-Control/"
        "recover_live_meteobridge_minutes_v2.py"
    )

    if not engine.is_file():
        raise RuntimeError("Recovery engine missing")

    command = [
        "python3",
        str(engine),
        "--db", str(weather),
        "--start", str(hour),
        "--end", str(hour + 3540),
        "--only", sensor,
        "--commit",
        "--delay", "2",
    ]

    # The command is passed only to a supplied test runner.
    # No subprocess module is imported or invoked here.
    result = runner(command)

    validate_lock_lease(lease, lock_path)

    if not isinstance(result, dict):
        raise ValueError("Invalid test execution result")

    returncode = result.get("returncode")

    if (
        not isinstance(returncode, int)
        or isinstance(returncode, bool)
    ):
        raise ValueError("Invalid subprocess return code")

    if returncode != 0:
        return {
            "status": "RECONCILIATION_REQUIRED",
            "returncode": returncode,
            "real_execution": False,
        }

    return {
        "status": "VERIFY_REQUIRED",
        "returncode": 0,
        "real_execution": False,
    }
