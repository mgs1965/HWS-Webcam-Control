#!/usr/bin/env python3
"""HWS Stage 3C guarded recovery execution preflight."""

import argparse
import importlib.util
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

RECOVERY = Path(__file__).resolve().with_name(
    "recover_live_meteobridge_minutes_v2.py"
)

PRODUCTION = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
).resolve()

MAX_ATTEMPTS = 5


def readonly(path):
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True
    )


def load_recovery():
    spec = importlib.util.spec_from_file_location(
        "hws_recovery_v2", RECOVERY
    )

    if spec is None or spec.loader is None:
        raise RuntimeError("Recovery module unavailable")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def missing_minutes(db, sensor_id, hour):
    observed = {
        ts for (ts,) in db.execute(
            """
            SELECT timestamp_utc
            FROM sensor_observation
            WHERE sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
            """,
            (sensor_id, hour, hour + 3600)
        )
        if ts % 60 == 0
    }

    expected = set(range(hour, hour + 3600, 60))

    return sorted(expected - observed)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--checkpoint",
        type=int,
        default=4
    )

    args = parser.parse_args()

    if args.checkpoint <= 0:
        parser.error("Invalid checkpoint ID")

    for path in (WEATHER, CHECKPOINTS, RECOVERY):
        if not path.is_file():
            raise SystemExit(
                f"Required file missing: {path}"
            )

    if WEATHER.resolve() == PRODUCTION:
        raise SystemExit("REFUSED: Production weather DB")

    if CHECKPOINTS.resolve() == PRODUCTION:
        raise SystemExit("REFUSED: Production checkpoint DB")

    recovery = load_recovery()

    print("===== STAGE 3C GUARDED EXECUTION =====")
    print("Mode: DRY RUN")
    print("Checkpoint:", args.checkpoint)
    print("Weather target:", WEATHER)
    print("Checkpoint database:", CHECKPOINTS)
    print()

    with readonly(CHECKPOINTS) as cp, \
         readonly(WEATHER) as weather:

        row = cp.execute(
            """
            SELECT station_id,
                   sensor_code,
                   hour_utc,
                   expected_missing,
                   remaining_missing,
                   attempt_count,
                   status,
                   next_retry_at,
                   terminal_failure
            FROM recovery_checkpoint
            WHERE id=?
            """,
            (args.checkpoint,)
        ).fetchone()

        if row is None:
            raise SystemExit("HOLD: Checkpoint missing")

        (
            station,
            code,
            hour,
            expected_missing,
            recorded_remaining,
            attempts,
            status,
            retry_at,
            terminal,
        ) = row

        print("===== CHECKPOINT STATE =====")
        print("Station:", station)
        print("Sensor:", code)
        print("Status:", status)
        print("Attempts:", attempts)
        print("Expected missing:", expected_missing)
        print("Recorded remaining:", recorded_remaining)

        if status == "COMPLETE":
            raise SystemExit(
                "HOLD: Completed checkpoint protected"
            )

        if terminal or attempts >= MAX_ATTEMPTS:
            raise SystemExit(
                "HOLD: Terminal checkpoint protected"
            )

        if status == "RUNNING":
            raise SystemExit(
                "HOLD: Checkpoint already running"
            )

        if status not in ("PENDING", "PARTIAL", "FAILED"):
            raise SystemExit(
                "HOLD: Invalid checkpoint status"
            )

        now = datetime.now(timezone.utc)

        if retry_at:
            due = datetime.fromisoformat(retry_at)

            if due.tzinfo is None or now < due:
                raise SystemExit(
                    "HOLD: Retry not yet eligible"
                )

        supported = {
            (st, destination)
            for source, st, destination, scale
            in recovery.SENSORS
        }

        if (station, code) not in supported:
            raise SystemExit(
                "HOLD: Unsupported recovery sensor"
            )

        sensor = weather.execute(
            """
            SELECT id
            FROM sensor
            WHERE station_id=?
              AND code=?
              AND is_active=1
            """,
            (station, code)
        ).fetchone()

        if sensor is None:
            raise SystemExit(
                "HOLD: Sensor mapping unavailable"
            )

        if hour < 0 or hour % 3600:
            raise SystemExit(
                "HOLD: Invalid historical hour"
            )

        start = hour
        end = hour + 3540

        now_ts = int(now.timestamp())

        if start < now_ts - recovery.MAX_HISTORY_SECONDS:
            raise SystemExit(
                "HOLD: Historical age limit exceeded"
            )

        if end > now_ts:
            raise SystemExit(
                "HOLD: Future recovery prohibited"
            )

        if end - start > recovery.MAX_WINDOW_SECONDS:
            raise SystemExit(
                "HOLD: Recovery window too large"
            )

        missing = missing_minutes(
            weather,
            sensor[0],
            hour
        )

        print()
        print("===== VERIFIED OBSERVATIONS =====")
        print("Expected minute slots:", 60)
        print("Observed:", 60 - len(missing))
        print("Actual missing:", len(missing))

        if not missing:
            raise SystemExit(
                "HOLD: No recovery needed; reconcile completion"
            )

        if len(missing) != recorded_remaining:
            raise SystemExit(
                "HOLD: Checkpoint count mismatch"
            )

        print()
        print("===== PROPOSED EXECUTION =====")
        print("Recovery script:", RECOVERY.name)
        print("Database:", WEATHER)

        print(
            "Start:",
            datetime.fromtimestamp(
                start, timezone.utc
            ).isoformat()
        )

        print(
            "End:",
            datetime.fromtimestamp(
                end, timezone.utc
            ).isoformat()
        )

        print("Sensor:", code)
        print("Maximum attempts:", MAX_ATTEMPTS)
        print("Commit destination: CLONE ONLY")

        print()
        print("PASS: GUARDED EXECUTION PREFLIGHT")
        print("No Meteobridge requests executed")
        print("No database changes made")


if __name__ == "__main__":
    main()
