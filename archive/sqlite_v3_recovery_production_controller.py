#!/usr/bin/env python3
"""HWS production recovery controller.

Stage 6 initial implementation: READ ONLY.
No recovery execution or database modifications.
"""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_recovery_production_station_health import (
    check_station,
)

from sqlite_v3_recovery_production_authorisation import (
    check_authorisation,
)

from sqlite_v3_recovery_production_preview_config import (
    PRODUCTION_WEATHER,
    RECOVERY_EXECUTION_ENABLED,
    validate,
)

CHECKPOINTS = Path(
    "/mnt/weathercam/data/hws_recovery_checkpoints.db"
)

MAX_ATTEMPTS = 5


def readonly(path):
    path = path.resolve()

    if not path.is_file():
        raise RuntimeError(f"Database missing: {path}")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def preflight(checkpoint_id):
    weather_path = validate()

    if RECOVERY_EXECUTION_ENABLED:
        raise RuntimeError(
            "Production execution unexpectedly enabled"
        )

    with readonly(CHECKPOINTS) as cp, \
         readonly(weather_path) as weather:

        row = cp.execute("""
            SELECT station_id,sensor_code,hour_utc,
                   status,remaining_missing,
                   attempt_count,terminal_failure,
                   next_retry_at
            FROM recovery_checkpoint
            WHERE id=?
        """, (checkpoint_id,)).fetchone()

        if row is None:
            raise RuntimeError("Checkpoint missing")

        (
            station, code, hour,
            status, remaining,
            attempts, terminal, retry_at
        ) = row

        if status not in ("PENDING", "PARTIAL", "FAILED"):
            raise RuntimeError(
                f"Checkpoint not eligible: {status}"
            )

        if terminal or attempts >= MAX_ATTEMPTS:
            raise RuntimeError("Terminal checkpoint protected")

        if remaining <= 0:
            raise RuntimeError("No outstanding observations")

        if hour < 0 or hour % 3600:
            raise RuntimeError("Invalid historical hour")

        now = datetime.now(timezone.utc)

        if hour + 3540 > int(now.timestamp()):
            raise RuntimeError("Future recovery prohibited")

        if hour < int(now.timestamp()) - 30 * 86400:
            raise RuntimeError("Historical limit exceeded")

        if retry_at:
            due = datetime.fromisoformat(retry_at)

            if due.tzinfo is None or now < due:
                raise RuntimeError("Retry not due")

        sensor = weather.execute("""
            SELECT s.id
            FROM sensor s
            JOIN weather_station w
              ON w.id=s.station_id
            WHERE s.station_id=?
              AND s.code=?
              AND s.is_active=1
              AND w.active=1
        """, (station, code)).fetchone()

        if sensor is None:
            raise RuntimeError("Active sensor mapping missing")

        observed = {
            ts for (ts,) in weather.execute("""
                SELECT timestamp_utc
                FROM sensor_observation
                WHERE sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (sensor[0], hour, hour + 3600))
            if ts % 60 == 0
        }

        actual_missing = len(
            set(range(hour, hour + 3600, 60))
            - observed
        )

        if actual_missing != remaining:
            raise RuntimeError(
                "Checkpoint requires reconciliation"
            )

        return station, code, hour, remaining


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--execute",
        action="store_true",
    )

    parser.add_argument(
        "--confirm-production-execution",
        action="store_true",
    )

    parser.add_argument(
        "--preview-handoff",
        action="store_true",
    )

    args = parser.parse_args()

    if args.preview_handoff and (
        args.execute or args.confirm_production_execution
    ):
        parser.error(
            "Preview cannot be combined with execution flags"
        )

    if args.confirm_production_execution and not args.execute:
        parser.error(
            "--confirm-production-execution requires --execute"
        )

    if args.execute:
        if not args.confirm_production_execution:
            parser.error(
                "Production execution requires explicit confirmation"
            )

        # Authorisation is checked before checkpoint access.
        check_authorisation()

        from sqlite_v3_recovery_production_lock import (
            controller_lock,
        )

        with controller_lock():
            # No execution implementation exists yet.
            raise RuntimeError(
                "Production execution path not implemented"
            )

    if args.checkpoint <= 0:
        parser.error("Checkpoint ID must be positive")

    if args.preview_handoff:
        from sqlite_v3_recovery_production_execute import (
            prepare_handoff,
        )

        result = prepare_handoff(args.checkpoint)

        print("===== PRODUCTION RECOVERY HAND-OFF =====")
        print("Mode: READ ONLY")
        print("Checkpoint:", result["checkpoint_id"])
        print("Station:", result["station"])
        print("Sensor:", result["sensor"])
        print("Hour:", result["hour"])
        print("Missing:", result["missing"])
        print("Station health:", result["station_health"])
        print("Weather:", result["weather"])
        print("Recovery engine:", result["command"][1])
        print("Recovery command prepared but NOT executed")
        print("Production execution: DISABLED")
        print("No database changes")
        print("No Meteobridge requests")
        return

    station, code, hour, missing = preflight(
        args.checkpoint
    )

    # Require the selected station to be healthy.
    station_health = check_station(
        PRODUCTION_WEATHER,
        station,
    )

    print("===== HWS PRODUCTION RECOVERY PREFLIGHT =====")
    print("Station health:", station_health)
    print("Mode: READ ONLY")
    print("Checkpoint:", args.checkpoint)
    print("Station:", station)
    print("Sensor:", code)
    print("Hour:", hour)
    print("Missing:", missing)
    print("Weather:", PRODUCTION_WEATHER)
    print("Checkpoints:", CHECKPOINTS)
    print()
    print("PASS: Production checkpoint preflight")
    print("Recovery execution: DISABLED")
    print("No database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
