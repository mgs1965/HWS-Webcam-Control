#!/usr/bin/env python3

import argparse
import csv
import datetime as dt
import math
import sqlite3
from pathlib import Path

UTC = dt.timezone.utc

SENSORS = {
    "temperature": (0, "th0temp"),
    "humidity": (0, "th0hum"),
    "pressure": (0, "thb0seapress"),
    "wind_gust": (0, "wind0wind"),
    "solar": (0, "sol0rad"),
    "uv": (0, "uv0index"),
    "ground_temperature": (0, "t3temp"),
}

EXPECTED_SAMPLES = 1440

FIELD_NAMES = [
    "day",
    "temperature_min",
    "temperature_max",
    "temperature_mean",
    "humidity_mean",
    "dew_point_mean",
    "pressure_min",
    "pressure_max",
    "pressure_mean",
    "rain_mm",
    "rain_source",
    "wind_gust_max_mph",
    "solar_max_wm2",
    "uv_max",
    "ground_temperature_min",
    "ground_temperature_max",
    "ground_temperature_mean",
    "observation_count",
    "expected_observation_count",
    "completeness_pct",
    "quality_flags",
]


def epoch(day):
    return int(
        dt.datetime.combine(
            day,
            dt.time.min,
            tzinfo=UTC,
        ).timestamp()
    )


def finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def dew_point_c(temperature_c, humidity_percent):
    if not finite(temperature_c) or not finite(humidity_percent):
        return None

    if humidity_percent <= 0 or humidity_percent > 100:
        return None

    # Magnus formula for water, suitable for routine weather summaries.
    a = 17.625
    b = 243.04

    gamma = (
        math.log(humidity_percent / 100.0)
        + (a * temperature_c) / (b + temperature_c)
    )

    return (b * gamma) / (a - gamma)


def sensor_catalogue(db):
    result = {}

    for name, (station_id, code) in SENSORS.items():
        row = db.execute(
            """
            SELECT id
            FROM sensor
            WHERE station_id=?
              AND code=?
            """,
            (station_id, code),
        ).fetchone()

        if not row:
            raise RuntimeError(
                f"Missing sensor mapping: station={station_id} code={code}"
            )

        result[name] = row[0]

    return result


def scalar_stats(db, sensor_id, start_ts, end_ts):
    return db.execute(
        """
        SELECT
            COUNT(value),
            MIN(value),
            MAX(value),
            AVG(value),
            0
        FROM sensor_observation
        WHERE sensor_id=?
          AND timestamp_utc>=?
          AND timestamp_utc<?
          AND value IS NOT NULL
        """,
        (sensor_id, start_ts, end_ts),
    ).fetchone()


def aggregate_flags(db, sensor_ids, start_ts, end_ts):
    placeholders = ",".join("?" for _ in sensor_ids)

    row = db.execute(
        f"""
        SELECT quality_flags
        FROM sensor_observation
        WHERE sensor_id IN ({placeholders})
          AND timestamp_utc>=?
          AND timestamp_utc<?
          AND quality_flags != 0
        """,
        (*sensor_ids, start_ts, end_ts),
    )

    flags = 0

    for (quality_flags,) in row:
        flags |= int(quality_flags or 0)

    return flags


def dew_stats(
    db,
    temperature_id,
    humidity_id,
    start_ts,
    end_ts,
):
    rows = db.execute(
        """
        SELECT
            t.value,
            h.value
        FROM sensor_observation t
        JOIN sensor_observation h
          ON h.timestamp_utc=t.timestamp_utc
         AND h.sensor_id=?
        WHERE t.sensor_id=?
          AND t.timestamp_utc>=?
          AND t.timestamp_utc<?
          AND t.value IS NOT NULL
          AND h.value IS NOT NULL
        ORDER BY t.timestamp_utc
        """,
        (
            humidity_id,
            temperature_id,
            start_ts,
            end_ts,
        ),
    )

    total = 0.0
    count = 0

    for temperature, humidity in rows:
        value = dew_point_c(temperature, humidity)

        if value is not None:
            total += value
            count += 1

    return total / count if count else None


def authoritative_rain(db, day_text):
    # Current live daily totals are authoritative because they come from
    # the validated Meteobridge rain0total-sumday expression.
    row = db.execute(
        """
        SELECT rain_today_mm
        FROM weather_daily
        WHERE day_utc=?
          AND rain_today_mm IS NOT NULL
        """,
        (day_text,),
    ).fetchone()

    if row and finite(row[0]):
        return row[0], "weather_daily"

    # Historical rain0total_min is mixed with aggregate injections.
    # Do not infer historical daily rain until those rows are classified.
    return None, "unresolved_historical"


def round_value(value, places=3):
    return round(value, places) if finite(value) else None


def build_day(db, ids, day):
    start_ts = epoch(day)
    end_ts = start_ts + 86400
    day_text = day.isoformat()

    temperature = scalar_stats(
        db,
        ids["temperature"],
        start_ts,
        end_ts,
    )

    humidity = scalar_stats(
        db,
        ids["humidity"],
        start_ts,
        end_ts,
    )

    pressure = scalar_stats(
        db,
        ids["pressure"],
        start_ts,
        end_ts,
    )

    wind = scalar_stats(
        db,
        ids["wind_gust"],
        start_ts,
        end_ts,
    )

    solar = scalar_stats(
        db,
        ids["solar"],
        start_ts,
        end_ts,
    )

    uv = scalar_stats(
        db,
        ids["uv"],
        start_ts,
        end_ts,
    )

    ground = scalar_stats(
        db,
        ids["ground_temperature"],
        start_ts,
        end_ts,
    )

    observation_count = int(temperature[0] or 0)

    completeness = (
        100.0 * observation_count / EXPECTED_SAMPLES
    )

    dew_mean = dew_stats(
        db,
        ids["temperature"],
        ids["humidity"],
        start_ts,
        end_ts,
    )

    rain_mm, rain_source = authoritative_rain(
        db,
        day_text,
    )

    quality_flags = aggregate_flags(
        db,
        list(ids.values()),
        start_ts,
        end_ts,
    )

    return {
        "day": day_text,
        "temperature_min": round_value(temperature[1]),
        "temperature_max": round_value(temperature[2]),
        "temperature_mean": round_value(temperature[3]),
        "humidity_mean": round_value(humidity[3]),
        "dew_point_mean": round_value(dew_mean),
        "pressure_min": round_value(pressure[1]),
        "pressure_max": round_value(pressure[2]),
        "pressure_mean": round_value(pressure[3]),
        "rain_mm": round_value(rain_mm),
        "rain_source": rain_source,
        "wind_gust_max_mph": round_value(wind[2]),
        "solar_max_wm2": round_value(solar[2]),
        "uv_max": round_value(uv[2]),
        "ground_temperature_min": round_value(ground[1]),
        "ground_temperature_max": round_value(ground[2]),
        "ground_temperature_mean": round_value(ground[3]),
        "observation_count": observation_count,
        "expected_observation_count": EXPECTED_SAMPLES,
        "completeness_pct": round(completeness, 3),
        "quality_flags": quality_flags,
    }


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Read-only preview of daily_summary rows from schema-v3 "
            "sensor observations."
        )
    )

    parser.add_argument(
        "--db",
        default="/mnt/weathercam/data/harpenden_weather.db",
    )

    parser.add_argument(
        "--start",
        default="2023-01-01",
    )

    parser.add_argument(
        "--end",
        default="2023-01-08",
        help="Exclusive end date",
    )

    parser.add_argument(
        "--csv",
        help="Optional output CSV path",
    )

    return parser.parse_args()


def main():
    args = parse_args()

    start = dt.date.fromisoformat(args.start)
    end = dt.date.fromisoformat(args.end)

    if start >= end:
        raise SystemExit("--start must be before --end")

    uri = (
        "file:"
        + Path(args.db).resolve().as_posix()
        + "?mode=ro"
    )

    db = sqlite3.connect(uri, uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=30000")

    try:
        ids = sensor_catalogue(db)
        rows = []

        day = start

        while day < end:
            rows.append(build_day(db, ids, day))
            day += dt.timedelta(days=1)

        print("READ-ONLY DRY RUN")
        print("Database:", args.db)
        print("Period:", start, "through", end - dt.timedelta(days=1))
        print("Rows:", len(rows))
        print()

        print(
            f"{'day':10} {'temp min':>8} {'temp max':>8} "
            f"{'temp mean':>9} {'dew':>7} {'press min':>9} "
            f"{'press max':>9} {'gust':>7} {'solar':>7} "
            f"{'rain':>7} {'complete':>9}"
        )

        print("-" * 112)

        for row in rows:
            def shown(name, width):
                value = row.get(name)

                if value is None:
                    return f"{'-':>{width}}"

                return f"{value:>{width}}"

            print(
                f"{row['day']:10} "
                f"{shown('temperature_min',8)} "
                f"{shown('temperature_max',8)} "
                f"{shown('temperature_mean',9)} "
                f"{shown('dew_point_mean',7)} "
                f"{shown('pressure_min',9)} "
                f"{shown('pressure_max',9)} "
                f"{shown('wind_gust_max_mph',7)} "
                f"{shown('solar_max_wm2',7)} "
                f"{shown('rain_mm',7)} "
                f"{row['completeness_pct']:8.3f}%"
            )

        complete_days = sum(
            row["completeness_pct"] >= 95.0
            for row in rows
        )

        unresolved_rain = sum(
            row["rain_mm"] is None
            for row in rows
        )

        print()
        print("Days >=95% complete:", complete_days)
        print("Historical rain left unresolved:", unresolved_rain)
        print("Database writes: 0")

        if args.csv:
            output = Path(args.csv)

            with output.open("w", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=FIELD_NAMES,
                )
                writer.writeheader()
                writer.writerows(rows)

            print("CSV written:", output)

    finally:
        db.close()


if __name__ == "__main__":
    main()
