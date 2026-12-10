#!/usr/bin/env python3
"""Stage 5B selected checkpoint registration.

Caller owns transaction commit/rollback.
"""

from datetime import datetime, timezone


def register_selected(cp, weather, item):
    if not cp.in_transaction:
        raise ValueError("Write transaction required")

    station = item["station"]
    code = item["sensor"]
    hour = item["hour"]

    if hour % 3600:
        raise ValueError("Historical hour not aligned")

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
        raise ValueError("Active sensor not found")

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

    missing = len(
        set(range(hour, hour + 3600, 60))
        - observed
    )

    if missing <= 0:
        raise ValueError("No missing observations")

    if missing != item["actual_remaining"]:
        raise ValueError("Missing count changed")

    existing = cp.execute("""
        SELECT id
        FROM recovery_checkpoint
        WHERE station_id=?
          AND sensor_code=?
          AND hour_utc=?
    """, (station, code, hour)).fetchone()

    if existing:
        raise ValueError("Checkpoint already registered")

    now = datetime.now(timezone.utc).isoformat()

    cursor = cp.execute("""
        INSERT INTO recovery_checkpoint(
            station_id,sensor_code,hour_utc,
            expected_missing,remaining_missing,
            created_at,updated_at
        )
        VALUES(?,?,?,?,?,?,?)
    """, (
        station, code, hour,
        missing, missing, now, now
    ))

    return cursor.lastrowid
