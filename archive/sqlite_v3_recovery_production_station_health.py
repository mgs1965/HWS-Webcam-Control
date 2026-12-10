#!/usr/bin/env python3
"""Read-only station-specific recovery health gate."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlite_v3_collector_health import classify

ANCHORS = {
    0: "th0temp",
    1: "th1!0temp",
    2: "th2!0temp",
}


def check_station(weather_path, station):
    if station not in ANCHORS:
        raise ValueError("Unsupported station")

    path = Path(weather_path).resolve()

    if not path.is_file():
        raise RuntimeError("Weather database missing")

    with sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    ) as db:
        latest = db.execute("""
            SELECT MAX(o.timestamp_utc)
            FROM sensor_observation o
            JOIN sensor s
              ON s.id=o.sensor_id
            WHERE s.station_id=?
              AND s.code=?
              AND o.source_resolution_minutes=1
        """, (
            station,
            ANCHORS[station],
        )).fetchone()[0]

    now = int(datetime.now(timezone.utc).timestamp())
    status = classify(latest, now)

    if status != "HEALTHY":
        raise RuntimeError(
            f"Station {station} recovery blocked: {status}"
        )

    return status
