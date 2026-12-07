#!/usr/bin/env python3
"""Read-only production recovery batch verification."""

from pathlib import Path

import sqlite_v3_recovery_batch_correlation as correlation

WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)


def verify(batch_id, station, code, hour):
    if batch_id <= 0:
        raise ValueError("Invalid recovery batch ID")

    original_db = correlation.DB

    try:
        correlation.DB = WEATHER

        return correlation.correlate(
            batch_id,
            station,
            code,
            hour,
        )

    finally:
        correlation.DB = original_db
