#!/usr/bin/env python3
"""HWS Stage 5A read-only collector health assessment."""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-v2-test-20261205.db"
)


def classify(latest, now):
    if latest is None:
        return "NO_DATA"

    age = now - latest

    if age < 0:
        return "REVIEW"

    if age < 300:
        return "HEALTHY"

    if age < 600:
        return "DEGRADED"

    return "COLLECTOR_STALE"


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB
    )

    args = parser.parse_args()

    if not args.db.is_file():
        parser.error("Database missing")

    with sqlite3.connect(
        f"{args.db.resolve().as_uri()}?mode=ro",
        uri=True
    ) as db:

        latest = db.execute("""
            SELECT MAX(timestamp_utc)
            FROM sensor_observation
            WHERE source_resolution_minutes=1
        """).fetchone()[0]

    now = int(datetime.now(timezone.utc).timestamp())

    status = classify(latest, now)

    anchors = {
        0: "th0temp",
        1: "th1!0temp",
        2: "th2!0temp",
    }

    station_health = {}

    with sqlite3.connect(
        f"{args.db.resolve().as_uri()}?mode=ro",
        uri=True
    ) as db:

        for station, code in anchors.items():
            row = db.execute(
                """
                SELECT MAX(o.timestamp_utc)
                FROM sensor_observation o
                JOIN sensor s ON s.id=o.sensor_id
                WHERE s.station_id=?
                  AND s.code=?
                  AND o.source_resolution_minutes=1
                """,
                (station, code)
            ).fetchone()

            station_latest = row[0]
            station_health[station] = (
                station_latest,
                classify(station_latest, now)
            )

    print("===== HWS COLLECTOR HEALTH =====")
    print("Mode: READ ONLY")
    print("Database:", args.db)
    print("Status:", status)

    if latest is not None:
        print(
            "Latest observation:",
            datetime.fromtimestamp(
                latest, timezone.utc
            ).isoformat()
        )

        print("Age seconds:", now - latest)

    print()
    print("===== STATION HEALTH =====")

    for station, (station_latest, state) in station_health.items():
        print(
            f"Station {station}: {state}",
            f"latest={station_latest}"
        )

    print()
    print("No database changes")
    print("No service changes")


if __name__ == "__main__":
    main()
