#!/usr/bin/env python3
"""HWS production recovery execution adapter.

Stage 6 preparation only.
Production writes are not implemented or authorised.
"""

import argparse
import stat
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_collector_health import classify

from sqlite_v3_recovery_atomic_start import start_atomic
from sqlite_v3_recovery_finalise import finalise_atomic
from sqlite_v3_recovery_production_controller import preflight
from sqlite_v3_recovery_production_station_health import check_station

DEPLOYMENT = Path("/opt/hws-recovery")

WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

CHECKPOINTS = Path(
    "/mnt/weathercam/data/hws_recovery_checkpoints.db"
)

RECOVERY = DEPLOYMENT / "recover_live_meteobridge_minutes_v2.py"

EXECUTION_ENABLED = False


def validate():
    """Validate production execution dependencies."""

    if EXECUTION_ENABLED:
        raise RuntimeError(
            "Production execution unexpectedly enabled"
        )

    if not DEPLOYMENT.is_dir():
        raise RuntimeError("Protected deployment missing")

    if not WEATHER.is_file():
        raise RuntimeError("Production weather database missing")

    if not CHECKPOINTS.is_file():
        raise RuntimeError("Production checkpoint database missing")

    required = [
        RECOVERY,
        DEPLOYMENT / "sqlite_v3_recovery_atomic_start.py",
        DEPLOYMENT / "sqlite_v3_recovery_finalise.py",
        DEPLOYMENT / "sqlite_v3_recovery_retry.py",
        DEPLOYMENT / "sqlite_v3_recovery_resume.py",
    ]

    deployment_info = DEPLOYMENT.lstat()

    if not stat.S_ISDIR(deployment_info.st_mode):
        raise RuntimeError("Invalid deployment directory")

    if deployment_info.st_uid != 0:
        raise RuntimeError("Deployment directory not root-owned")

    if deployment_info.st_mode & 0o022:
        raise RuntimeError("Deployment directory writable by others")

    for path in required:
        if not path.is_file():
            raise RuntimeError(
                f"Execution dependency missing: {path.name}"
            )

        info = path.lstat()

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(
                f"Invalid execution dependency: {path.name}"
            )

        if info.st_uid != 0:
            raise RuntimeError(
                f"Execution dependency not root-owned: {path.name}"
            )

        if info.st_mode & 0o022:
            raise RuntimeError(
                f"Execution dependency writable by others: {path.name}"
            )

    with sqlite3.connect(
        f"{WEATHER.resolve().as_uri()}?mode=ro",
        uri=True,
    ) as db:
        latest = db.execute("""
            SELECT MAX(timestamp_utc)
            FROM sensor_observation
            WHERE source_resolution_minutes=1
        """).fetchone()[0]

    now = int(datetime.now(timezone.utc).timestamp())

    health = classify(latest, now)

    if health != "HEALTHY":
        raise RuntimeError(
            f"Collector health gate blocked: {health}"
        )

    return WEATHER, CHECKPOINTS


def prepare_handoff(checkpoint_id):
    """Prepare a read-only recovery command.

    Does not execute recovery or modify databases.
    """

    if checkpoint_id <= 0:
        raise ValueError("Invalid checkpoint ID")

    weather, checkpoints = validate()

    station, code, hour, missing = preflight(
        checkpoint_id
    )

    health = check_station(weather, station)

    command = [
        "/usr/bin/python3",
        str(RECOVERY),
        "--db", str(weather),
        "--start", str(hour),
        "--end", str(hour + 3540),
        "--only", code,
    ]

    if "--commit" in command:
        raise RuntimeError("Unsafe recovery command")

    return {
        "checkpoint_id": checkpoint_id,
        "station": station,
        "sensor": code,
        "hour": hour,
        "missing": missing,
        "station_health": health,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "command": command,
        "execution_enabled": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True,
    )

    args = parser.parse_args()

    if args.checkpoint <= 0:
        parser.error("Positive checkpoint ID required")

    weather, checkpoints = validate()

    print("===== PRODUCTION EXECUTION ADAPTER =====")
    print("Mode: CONFIGURATION VALIDATION ONLY")
    print("Weather:", weather)
    print("Checkpoints:", checkpoints)
    print("Deployment:", DEPLOYMENT)
    print("Recovery engine:", RECOVERY)
    print()
    print("Production execution: DISABLED")
    print("No database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
