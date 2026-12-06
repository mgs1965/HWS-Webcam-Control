#!/usr/bin/env python3
"""HWS Stage 3C controlled checkpoint registration."""

import argparse
import importlib.util
import sqlite3
from collections import defaultdict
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
)

MAX_REQUESTS = 10
MIN_COVERAGE = 0.70

CORE = {
    "th0temp", "th0hum",
    "th1!0temp", "th1!0hum",
    "th2!0temp", "th2!0hum",
    "thb0temp", "thb1!0temp",
    "wind1wind", "wind1avgwind",
    "wind2!0wind", "wind2!0avgwind",
}


def parse_utc(value):
    dt = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if dt.tzinfo is None:
        raise ValueError("Timezone required")

    return int(dt.timestamp())


def utc(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")


def readonly(path):
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True
    )


def supported_sensors():
    spec = importlib.util.spec_from_file_location(
        "hws_recovery", RECOVERY
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return {
        (station, code)
        for source, station, code, scale
        in module.SENSORS
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--start",
        default="2026-12-04T10:00:00Z"
    )

    parser.add_argument(
        "--end",
        default="2026-12-04T16:00:00Z"
    )

    parser.add_argument(
        "--max-requests",
        type=int,
        default=10
    )

    parser.add_argument(
        "--commit",
        action="store_true"
    )

    args = parser.parse_args()

    start = parse_utc(args.start)
    end = parse_utc(args.end)

    now = int(datetime.now(timezone.utc).timestamp())

    if start >= end:
        parser.error("Invalid recovery window")

    if end - start > 6 * 3600:
        parser.error("Maximum window exceeded")

    if start % 60 or end % 60:
        parser.error("Window must be minute-aligned")

    if end > now:
        parser.error("Future recovery prohibited")

    if start < now - 30 * 86400:
        parser.error("Historical age limit exceeded")

    if not 1 <= args.max_requests <= MAX_REQUESTS:
        parser.error("Maximum ten requests")

    if not WEATHER.is_file():
        raise SystemExit("Weather clone missing")

    if not CHECKPOINTS.is_file():
        raise SystemExit("Checkpoint database missing")

    if not RECOVERY.is_file():
        raise SystemExit("Recovery definitions missing")

    if WEATHER.resolve() == PRODUCTION.resolve():
        raise SystemExit("Production weather DB prohibited")

    if CHECKPOINTS.resolve() == PRODUCTION.resolve():
        raise SystemExit("Production checkpoint DB prohibited")

    supported = supported_sensors()

    expected = set(range(start, end, 60))

    with readonly(WEATHER) as weather:

        sensors = weather.execute("""
            SELECT s.id,s.station_id,s.code
            FROM sensor s
            JOIN weather_station w
              ON w.id=s.station_id
            WHERE s.is_active=1
              AND w.active=1
            ORDER BY s.station_id,s.id
        """).fetchall()

        observed = defaultdict(set)

        for sid, ts in weather.execute("""
            SELECT sensor_id,timestamp_utc
            FROM sensor_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
        """, (start, end)):

            if ts % 60 == 0:
                observed[sid].add(ts)

        candidates = []

        for sid, station, code in sensors:

            if (station, code) not in supported:
                continue

            actual = observed[sid]

            if len(actual) / len(expected) < MIN_COVERAGE:
                continue

            if not actual:
                continue

            first = min(actual)
            last = max(actual)

            missing = [
                ts for ts in expected
                if first <= ts <= last
                and ts not in actual
            ]

            hours = {
                (ts // 3600) * 3600
                for ts in missing
            }

            for hour in sorted(hours):

                # Verify the entire historical hour.
                full_hour = {
                    ts for (ts,) in weather.execute("""
                        SELECT timestamp_utc
                        FROM sensor_observation
                        WHERE sensor_id=?
                          AND timestamp_utc>=?
                          AND timestamp_utc<?
                          AND source_resolution_minutes=1
                    """, (sid, hour, hour + 3600))
                    if ts % 60 == 0
                }

                required = set(
                    range(hour, hour + 3600, 60)
                )

                actual_missing = len(
                    required - full_hour
                )

                if actual_missing == 0:
                    continue

                candidates.append({
                    "station": station,
                    "sensor": code,
                    "hour": hour,
                    "missing": actual_missing,
                    "core": code in CORE,
                })

    candidates.sort(
        key=lambda r: (
            0 if r["core"] else 1,
            -r["missing"],
            r["hour"],
            r["station"],
            r["sensor"],
        )
    )

    mode = "COMMIT" if args.commit else "DRY RUN"

    print("===== STAGE 3C CHECKPOINT REGISTRATION =====")
    print("Mode:", mode)
    print("Weather:", WEATHER)
    print("Checkpoints:", CHECKPOINTS)
    print("Window:", utc(start), "to", utc(end))
    print()

    # Only the approved checkpoint database is writable.
    if args.commit:
        cp = sqlite3.connect(str(CHECKPOINTS))
        cp.execute("BEGIN IMMEDIATE")
    else:
        cp = readonly(CHECKPOINTS)

    try:
        selected = []
        existing = 0

        for item in candidates:
            row = cp.execute("""
                SELECT id,status
                FROM recovery_checkpoint
                WHERE station_id=?
                  AND sensor_code=?
                  AND hour_utc=?
            """, (
                item["station"],
                item["sensor"],
                item["hour"]
            )).fetchone()

            if row is not None:
                existing += 1
                continue

            if len(selected) >= args.max_requests:
                continue

            selected.append(item)

        print("===== SELECTED NEW CHECKPOINTS =====")

        for index, item in enumerate(selected, 1):

            print(
                f"{index:2}. "
                f"station={item['station']} "
                f"sensor={item['sensor']} "
                f"hour={utc(item['hour'])} "
                f"verified_missing={item['missing']}"
            )

        inserted = 0

        if args.commit:
            timestamp = datetime.now(
                timezone.utc
            ).isoformat()

            for item in selected:
                cursor = cp.execute("""
                    INSERT OR IGNORE INTO recovery_checkpoint(
                        station_id,
                        sensor_code,
                        hour_utc,
                        expected_missing,
                        remaining_missing,
                        created_at,
                        updated_at
                    )
                    VALUES(?,?,?,?,?,?,?)
                """, (
                    item["station"],
                    item["sensor"],
                    item["hour"],
                    item["missing"],
                    item["missing"],
                    timestamp,
                    timestamp
                ))

                inserted += cursor.rowcount

            if inserted != len(selected):
                raise RuntimeError(
                    "Unexpected registration conflict"
                )

            cp.commit()

        print()
        print("===== SUMMARY =====")
        print("Verified candidates:", len(candidates))
        print("Existing checkpoints skipped:", existing)
        print("Selected new checkpoints:", len(selected))
        print("Inserted checkpoints:", inserted)

        print()
        print(
            "No Meteobridge requests executed"
        )
        print(
            "Weather database unchanged"
        )

    except BaseException:
        if args.commit:
            cp.rollback()
        raise

    finally:
        cp.close()

    print("STAGE 3C REGISTRATION COMPLETE")


if __name__ == "__main__":
    main()
