#!/usr/bin/env python3
"""Stage 7 clone-only weather recovery preflight.

Read-only validation.
No recovery execution or database modifications.
"""

import sqlite3
from datetime import datetime, timezone

from sqlite_v3_recovery_stage7_execution_coordinator import (
    validate_paths,
)
from sqlite_v3_collector_health import classify
from sqlite_v3_recovery_production_station_health import (
    check_station,
)
from recover_live_meteobridge_minutes_v2 import (
    SENSORS,
    MAX_HISTORY_SECONDS,
    MAX_WINDOW_SECONDS,
)

def check(weather_path, checkpoint_path, eligibility):
    """Validate sensor, observations, history and health."""

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    station = eligibility["station"]
    code = eligibility["sensor"]
    hour = eligibility["hour"]
    expected = eligibility["missing"]

    supported = {
        (station_id, destination)
        for source, station_id, destination, scale in SENSORS
    }

    if (station, code) not in supported:
        raise RuntimeError("Unsupported recovery sensor")

    now = int(datetime.now(timezone.utc).timestamp())

    if hour < now - MAX_HISTORY_SECONDS:
        raise RuntimeError("Recovery history limit exceeded")

    if hour + 3540 > now:
        raise RuntimeError("Future recovery prohibited")

    if 3540 > MAX_WINDOW_SECONDS:
        raise RuntimeError("Recovery window too large")

    with sqlite3.connect(
        f"{weather.as_uri()}?mode=ro",
        uri=True,
    ) as db:

        sensor = db.execute("""
            SELECT id
            FROM sensor
            WHERE station_id=?
              AND code=?
              AND is_active=1
        """, (station, code)).fetchone()

        if sensor is None:
            raise RuntimeError("Active sensor mapping missing")

        sensor_id = sensor[0]

        observed = {
            ts for (ts,) in db.execute("""
                SELECT timestamp_utc
                FROM sensor_observation
                WHERE sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (
                sensor_id,
                hour,
                hour + 3600,
            ))
            if ts % 60 == 0
        }

        actual_missing = len(
            set(range(hour, hour + 3600, 60)) - observed
        )

        latest = db.execute("""
            SELECT MAX(timestamp_utc)
            FROM sensor_observation
            WHERE source_resolution_minutes=1
        """).fetchone()[0]

    if actual_missing != expected or actual_missing == 0:
        raise RuntimeError(
            "Checkpoint missing count requires reconciliation"
        )

    collector_health = classify(latest, now)

    if collector_health != "HEALTHY":
        raise RuntimeError(
            f"Collector health blocked: {collector_health}"
        )

    station_health = check_station(weather, station)

    return {
        "sensor_id": sensor_id,
        "missing": actual_missing,
        "collector_health": collector_health,
        "station_health": station_health,
        "execution_enabled": False,
    }
