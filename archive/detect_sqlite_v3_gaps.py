#!/usr/bin/env python3
"""HWS SQLite v3 read-only gap detector, Stage 2B."""

import argparse
import importlib.util
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = (
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-v2-test-20261205.db"
)

RECOVERY_SCRIPT = Path(__file__).resolve().with_name(
    "recover_live_meteobridge_minutes_v2.py"
)

MAX_HOURS = 6
MAX_HISTORY_DAYS = 30
GRACE_MINUTES = 10

ANCHORS = {
    0: "th0temp",
    1: "th1!0temp",
    2: "th2!0temp",
}


def utc(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")


def load_recovery_sensors():
    spec = importlib.util.spec_from_file_location(
        "hws_recovery_v2", RECOVERY_SCRIPT
    )

    if spec is None or spec.loader is None:
        raise SystemExit("Recovery definitions unavailable")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return {
        (station, code)
        for source, station, code, scale
        in module.SENSORS
    }


def group_minutes(minutes):
    minutes = sorted(set(minutes))

    if not minutes:
        return []

    groups = []
    first = previous = minutes[0]

    for ts in minutes[1:]:
        if ts == previous + 60:
            previous = ts
        else:
            groups.append((first, previous))
            first = previous = ts

    groups.append((first, previous))
    return groups


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--hours", type=int, default=6)
    parser.add_argument(
        "--min-coverage", type=float, default=0.70
    )
    parser.add_argument(
        "--max-report", type=int, default=10
    )
    parser.add_argument(
        "--grace-minutes",
        type=int,
        default=GRACE_MINUTES
    )

    args = parser.parse_args()

    if not 1 <= args.hours <= MAX_HOURS:
        parser.error("--hours must be 1 through 6")

    if not 0 < args.min_coverage <= 1:
        parser.error("--min-coverage must be (0,1]")

    if not 1 <= args.max_report <= 100:
        parser.error("--max-report must be 1 through 100")

    if not 0 <= args.grace_minutes <= 60:
        parser.error("--grace-minutes must be 0 through 60")

    path = Path(args.db).resolve()

    if not path.is_file():
        raise SystemExit("Database not found")

    supported = load_recovery_sensors()

    db = sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True
    )

    try:
        latest = db.execute(
            """
            SELECT MAX(timestamp_utc)
            FROM sensor_observation
            WHERE source_resolution_minutes=1
            """
        ).fetchone()[0]

        if latest is None:
            raise SystemExit("No minute observations")

        now = int(datetime.now(timezone.utc).timestamp())

        if latest > now:
            raise SystemExit("Future timestamps detected")

        if latest < now - MAX_HISTORY_DAYS * 86400:
            raise SystemExit("Outside recovery horizon")

        end = (
            (latest // 60) * 60
            - args.grace_minutes * 60
        )

        start = end - args.hours * 3600

        expected = set(range(start, end, 60))

        sensors = db.execute(
            """
            SELECT s.id,s.station_id,s.code
            FROM sensor s
            JOIN weather_station w
              ON w.id=s.station_id
            WHERE s.is_active=1
              AND w.active=1
            ORDER BY s.station_id,s.id
            """
        ).fetchall()

        observations = defaultdict(set)

        for sid, ts in db.execute(
            """
            SELECT sensor_id,timestamp_utc
            FROM sensor_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
            """,
            (start, end)
        ):
            if ts % 60 == 0:
                observations[sid].add(ts)

        anchor_ids = {}

        for sid, station, code in sensors:
            if ANCHORS.get(station) == code:
                anchor_ids[station] = sid

        if set(anchor_ids) != set(ANCHORS):
            raise SystemExit(
                "Missing reference station sensors"
            )

        anchor_missing = {
            station: expected - observations[sid]
            for station, sid in anchor_ids.items()
        }

        shared_outages = set.intersection(
            *anchor_missing.values()
        )

        print("===== HWS GAP DETECTOR STAGE 2B =====")
        print("Mode: READ ONLY")
        print("Database:", path)
        print("Start:", utc(start))
        print("End:", utc(end))
        print("Expected minutes:", len(expected))
        print("Grace minutes:", args.grace_minutes)
        print()

        print("===== REFERENCE STATIONS =====")

        for station in sorted(anchor_missing):
            print(
                f"Station {station}: "
                f"{len(anchor_missing[station])} missing"
            )

        print(
            "Shared collector-outage candidates:",
            len(shared_outages)
        )

        print()

        summary = defaultdict(int)
        request_hours = set()
        recovery_minutes = 0
        recovery_groups = 0

        for sid, station, code in sensors:
            actual = observations[sid]
            coverage = len(actual) / len(expected)

            key = (station, code)

            if coverage < args.min_coverage:
                summary["UNAVAILABLE"] += 1
                continue

            if key not in supported:
                summary["UNSUPPORTED"] += 1
                continue

            if not actual:
                summary["UNAVAILABLE"] += 1
                continue

            first = min(actual)
            last = max(actual)

            sensor_expected = {
                ts for ts in expected
                if first <= ts <= last
            }

            missing = sorted(sensor_expected - actual)

            summary["ELIGIBLE"] += 1

            if not missing:
                continue

            outage_minutes = [
                ts for ts in missing
                if ts in shared_outages
            ]

            sensor_minutes = [
                ts for ts in missing
                if ts not in shared_outages
            ]

            summary["COLLECTOR_OUTAGE_MINUTES"] += len(
                outage_minutes
            )

            summary["SENSOR_GAP_MINUTES"] += len(
                sensor_minutes
            )

            groups = group_minutes(missing)

            recovery_minutes += len(missing)
            recovery_groups += len(groups)

            for ts in missing:
                request_hours.add(
                    (station, code, (ts // 3600) * 3600)
                )

            print(
                f"Station {station} | {code} "
                f"| coverage={coverage:.1%} "
                f"| missing={len(missing)} "
                f"| outage={len(outage_minutes)} "
                f"| sensor={len(sensor_minutes)}"
            )

            for first_gap, last_gap in groups[
                :args.max_report
            ]:
                duration = (
                    (last_gap - first_gap) // 60 + 1
                )

                category = (
                    "COLLECTOR_OUTAGE"
                    if all(
                        ts in shared_outages
                        for ts in range(
                            first_gap,
                            last_gap + 60,
                            60
                        )
                    )
                    else "SENSOR_GAP"
                )

                print(
                    f"  {category}: "
                    f"{utc(first_gap)} to "
                    f"{utc(last_gap)} "
                    f"({duration} min)"
                )

            if len(groups) > args.max_report:
                print(
                    "  Additional groups:",
                    len(groups) - args.max_report
                )

        print()
        print("===== SUMMARY =====")

        print("Active sensors:", len(sensors))
        print("Eligible sensors:", summary["ELIGIBLE"])
        print("Unavailable sensors:", summary["UNAVAILABLE"])
        print("Unsupported sensors:", summary["UNSUPPORTED"])

        print(
            "Collector-outage sensor-minutes:",
            summary["COLLECTOR_OUTAGE_MINUTES"]
        )

        print(
            "Sensor-specific missing minutes:",
            summary["SENSOR_GAP_MINUTES"]
        )

        print("Recovery candidate minutes:", recovery_minutes)
        print("Recovery gap groups:", recovery_groups)

        print(
            "Estimated sensor-hour requests:",
            len(request_hours)
        )

        print()
        print("No recovery requests executed")
        print("No database changes made")
        print("READ-ONLY DETECTION COMPLETE")

    finally:
        db.close()


if __name__ == "__main__":
    main()
