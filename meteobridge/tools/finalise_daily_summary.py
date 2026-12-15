#!/usr/bin/env python3

"""
Finalise one completed UTC weather day in SQLite.

The script:
  * reads canonical observations from sensor_observation;
  * writes or updates one daily_summary row;
  * rebuilds the affected monthly_summary row;
  * takes rainfall only from weather_daily;
  * never contacts Meteobridge;
  * supports a rollback-only dry-run.

Defaults to yesterday in UTC.
"""

import argparse
import calendar
import datetime as dt
import math
import os
import sqlite3
import sys
from pathlib import Path


UTC = dt.timezone.utc

EXPECTED_MINUTES_PER_DAY = 1440
PARTIAL_OBSERVATION = 128

DEFAULT_DATABASE = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

SENSORS = {
    "temperature": (0, "th0temp"),
    "humidity": (0, "th0hum"),
    "pressure": (0, "thb0seapress"),
    "wind_gust": (0, "wind0wind"),
    "solar": (0, "sol0rad"),
    "uv": (0, "uv0index"),
    "ground_temperature": (0, "t3temp"),
}


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Finalise one completed UTC weather day and its month "
            "from canonical SQLite observations."
        )
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DATABASE,
        help="Path to harpenden_weather.db",
    )

    parser.add_argument(
        "--date",
        help=(
            "UTC day to finalise as YYYY-MM-DD. "
            "Defaults to yesterday."
        ),
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Calculate and display changes, then roll back "
            "the transaction."
        ),
    )

    parser.add_argument(
        "--allow-current-day",
        action="store_true",
        help=(
            "Allow the current UTC day to be finalised. "
            "Intended only for controlled diagnostics."
        ),
    )

    parser.add_argument(
        "--minimum-completeness",
        type=float,
        default=95.0,
        help=(
            "Completeness percentage below which "
            "PARTIAL_OBSERVATION is applied."
        ),
    )

    return parser.parse_args()


def finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def round_value(value, places=3):
    if not finite(value):
        return None

    return round(float(value), places)


def utc_epoch(day):
    return int(
        dt.datetime.combine(
            day,
            dt.time.min,
            tzinfo=UTC,
        ).timestamp()
    )


def iso_utc(timestamp):
    return dt.datetime.fromtimestamp(
        timestamp,
        UTC,
    ).isoformat().replace("+00:00", "Z")


def target_date(date_text):
    today = dt.datetime.now(UTC).date()

    if date_text:
        return dt.date.fromisoformat(date_text)

    return today - dt.timedelta(days=1)


def validate_target(day, allow_current_day):
    today = dt.datetime.now(UTC).date()

    if day > today:
        raise ValueError(
            f"Cannot finalise future day {day.isoformat()}"
        )

    if day == today and not allow_current_day:
        raise ValueError(
            "Refusing to finalise the current UTC day. "
            "Use --allow-current-day only for controlled diagnostics."
        )


def connect_database(path):
    if not path.is_file():
        raise FileNotFoundError(
            f"Database not found: {path}"
        )

    connection = sqlite3.connect(
        str(path),
        timeout=60,
    )

    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=60000")

    return connection


def validate_schema(connection):
    required_tables = {
        "sensor",
        "sensor_observation",
        "weather_daily",
        "daily_summary",
        "monthly_summary",
        "rainfall_provenance",
        "source_system",
        "quality_flag",
    }

    existing = {
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='table'
            """
        )
    }

    missing = required_tables - existing

    if missing:
        raise RuntimeError(
            "Required table(s) missing: "
            + ", ".join(sorted(missing))
        )

    row = connection.execute(
        """
        SELECT code
        FROM quality_flag
        WHERE bit=?
        """,
        (PARTIAL_OBSERVATION,),
    ).fetchone()

    if not row or row["code"] != "PARTIAL_OBSERVATION":
        raise RuntimeError(
            "Quality bit 128 is not registered as "
            "PARTIAL_OBSERVATION"
        )


def sensor_catalogue(connection):
    catalogue = {}

    for name, (station_id, code) in SENSORS.items():
        row = connection.execute(
            """
            SELECT id
            FROM sensor
            WHERE station_id=?
              AND code=?
            """,
            (
                station_id,
                code,
            ),
        ).fetchone()

        if not row:
            raise RuntimeError(
                "Missing sensor mapping: "
                f"station={station_id} code={code}"
            )

        catalogue[name] = int(row["id"])

    return catalogue


def scalar_statistics(
    connection,
    sensor_id,
    start_timestamp,
    end_timestamp,
):
    row = connection.execute(
        """
        SELECT
            COUNT(value) AS value_count,
            MIN(value) AS minimum,
            MAX(value) AS maximum,
            AVG(value) AS average
        FROM sensor_observation
        WHERE sensor_id=?
          AND timestamp_utc>=?
          AND timestamp_utc<?
          AND value IS NOT NULL
        """,
        (
            sensor_id,
            start_timestamp,
            end_timestamp,
        ),
    ).fetchone()

    return {
        "count": int(row["value_count"] or 0),
        "minimum": row["minimum"],
        "maximum": row["maximum"],
        "average": row["average"],
    }


def combined_quality_flags(
    connection,
    sensor_ids,
    start_timestamp,
    end_timestamp,
):
    placeholders = ",".join(
        "?" for _ in sensor_ids
    )

    rows = connection.execute(
        f"""
        SELECT quality_flags
        FROM sensor_observation
        WHERE sensor_id IN ({placeholders})
          AND timestamp_utc>=?
          AND timestamp_utc<?
          AND quality_flags!=0
        """,
        (
            *sensor_ids,
            start_timestamp,
            end_timestamp,
        ),
    )

    result = 0

    for row in rows:
        result |= int(row["quality_flags"] or 0)

    return result


def dew_point_c(temperature_c, humidity_percent):
    if not finite(temperature_c):
        return None

    if not finite(humidity_percent):
        return None

    if humidity_percent <= 0 or humidity_percent > 100:
        return None

    # Magnus formula over water.
    a = 17.625
    b = 243.04

    gamma = (
        math.log(humidity_percent / 100.0)
        + (
            a * temperature_c
            / (b + temperature_c)
        )
    )

    denominator = a - gamma

    if denominator == 0:
        return None

    return b * gamma / denominator


def dew_point_mean(
    connection,
    temperature_sensor_id,
    humidity_sensor_id,
    start_timestamp,
    end_timestamp,
):
    rows = connection.execute(
        """
        SELECT
            temperature.value AS temperature_c,
            humidity.value AS humidity_percent
        FROM sensor_observation temperature
        JOIN sensor_observation humidity
          ON humidity.timestamp_utc=temperature.timestamp_utc
         AND humidity.sensor_id=?
        WHERE temperature.sensor_id=?
          AND temperature.timestamp_utc>=?
          AND temperature.timestamp_utc<?
          AND temperature.value IS NOT NULL
          AND humidity.value IS NOT NULL
        ORDER BY temperature.timestamp_utc
        """,
        (
            humidity_sensor_id,
            temperature_sensor_id,
            start_timestamp,
            end_timestamp,
        ),
    )

    total = 0.0
    count = 0

    for row in rows:
        value = dew_point_c(
            row["temperature_c"],
            row["humidity_percent"],
        )

        if value is not None:
            total += value
            count += 1

    if not count:
        return None

    return total / count


def authoritative_daily_rain(
    connection,
    day_text,
):
    row = connection.execute(
        """
        SELECT
            rain_today_mm,
            updated_at_utc
        FROM weather_daily
        WHERE day_utc=?
          AND rain_today_mm IS NOT NULL
        """,
        (day_text,),
    ).fetchone()

    if not row:
        return None, None

    if not finite(row["rain_today_mm"]):
        return None, row["updated_at_utc"]

    return (
        float(row["rain_today_mm"]),
        row["updated_at_utc"],
    )


def build_daily_summary(
    connection,
    catalogue,
    day,
    minimum_completeness,
):
    start_timestamp = utc_epoch(day)
    end_timestamp = start_timestamp + 86400
    day_text = day.isoformat()

    temperature = scalar_statistics(
        connection,
        catalogue["temperature"],
        start_timestamp,
        end_timestamp,
    )

    humidity = scalar_statistics(
        connection,
        catalogue["humidity"],
        start_timestamp,
        end_timestamp,
    )

    pressure = scalar_statistics(
        connection,
        catalogue["pressure"],
        start_timestamp,
        end_timestamp,
    )

    wind_gust = scalar_statistics(
        connection,
        catalogue["wind_gust"],
        start_timestamp,
        end_timestamp,
    )

    solar = scalar_statistics(
        connection,
        catalogue["solar"],
        start_timestamp,
        end_timestamp,
    )

    uv = scalar_statistics(
        connection,
        catalogue["uv"],
        start_timestamp,
        end_timestamp,
    )

    ground = scalar_statistics(
        connection,
        catalogue["ground_temperature"],
        start_timestamp,
        end_timestamp,
    )

    observation_count = temperature["count"]

    completeness_pct = (
        100.0
        * observation_count
        / EXPECTED_MINUTES_PER_DAY
    )

    quality_flags = combined_quality_flags(
        connection,
        list(catalogue.values()),
        start_timestamp,
        end_timestamp,
    )

    if completeness_pct < minimum_completeness:
        quality_flags |= PARTIAL_OBSERVATION

    rain_mm, rain_updated_at = (
        authoritative_daily_rain(
            connection,
            day_text,
        )
    )

    summary = {
        "day": day_text,
        "temperature_min": round_value(
            temperature["minimum"]
        ),
        "temperature_max": round_value(
            temperature["maximum"]
        ),
        "temperature_mean": round_value(
            temperature["average"]
        ),
        "humidity_mean": round_value(
            humidity["average"]
        ),
        "dew_point_mean": round_value(
            dew_point_mean(
                connection,
                catalogue["temperature"],
                catalogue["humidity"],
                start_timestamp,
                end_timestamp,
            )
        ),
        "pressure_min": round_value(
            pressure["minimum"]
        ),
        "pressure_max": round_value(
            pressure["maximum"]
        ),
        "pressure_mean": round_value(
            pressure["average"]
        ),
        "rain_mm": round_value(rain_mm),
        "wind_gust_max_mph": round_value(
            wind_gust["maximum"]
        ),
        "solar_max_wm2": round_value(
            solar["maximum"]
        ),
        "uv_max": round_value(
            uv["maximum"]
        ),
        "ground_temperature_min": round_value(
            ground["minimum"]
        ),
        "ground_temperature_max": round_value(
            ground["maximum"]
        ),
        "ground_temperature_mean": round_value(
            ground["average"]
        ),
        "observation_count": observation_count,
        "expected_observation_count":
            EXPECTED_MINUTES_PER_DAY,
        "completeness_pct": round(
            completeness_pct,
            3,
        ),
        "quality_flags": quality_flags,
        "rain_updated_at": rain_updated_at,
    }

    return summary


def register_rainfall_provenance(connection, daily):
    """Register independently reconciled authoritative daily rainfall.

    Existing provenance is never overwritten.
    This function runs inside the finaliser transaction.
    """
    day = daily["day"]
    rain = daily["rain_mm"]

    if rain is None:
        return False

    if not finite(rain) or rain < 0:
        raise RuntimeError(
            f"Invalid authoritative rainfall for {day}"
        )

    source = connection.execute(
        """
        SELECT id
        FROM source_system
        WHERE code='METEOBRIDGE_LIVE'
        """
    ).fetchone()

    if source is None:
        raise RuntimeError(
            "METEOBRIDGE_LIVE source not found"
        )

    authoritative = connection.execute(
        """
        SELECT rain_today_mm
        FROM weather_daily
        WHERE day_utc=?
        """,
        (day,),
    ).fetchone()

    if (
        authoritative is None
        or authoritative["rain_today_mm"] is None
    ):
        return False

    observed = authoritative["rain_today_mm"]

    if not finite(observed) or observed < 0:
        raise RuntimeError(
            f"Invalid Meteobridge rainfall for {day}"
        )

    if abs(float(observed) - float(rain)) > 0.000001:
        raise RuntimeError(
            f"Rainfall reconciliation failed for {day}: "
            f"daily_summary={rain}, weather_daily={observed}"
        )

    audit_date = (
        dt.date.fromisoformat(day)
        + dt.timedelta(days=1)
    ).isoformat()

    cursor = connection.execute(
        """
        INSERT INTO rainfall_provenance(
            day_utc,
            classification,
            source_system_id,
            method,
            observation_count,
            confidence,
            audit_reference,
            notes
        )
        VALUES(
            ?,
            'AUTHORITATIVE_DAILY',
            ?,
            'Meteobridge weather_daily sumday',
            NULL,
            'AUTHORITATIVE',
            ?,
            'Registered by nightly finaliser'
        )
        ON CONFLICT(day_utc) DO NOTHING
        """,
        (
            day,
            source["id"],
            "nightly-" + audit_date,
        ),
    )

    return cursor.rowcount == 1


def existing_daily_summary(connection, day_text):
    return connection.execute(
        """
        SELECT *
        FROM daily_summary
        WHERE day=?
        """,
        (day_text,),
    ).fetchone()


def upsert_daily_summary(connection, summary):
    connection.execute(
        """
        INSERT INTO daily_summary(
            day,
            temperature_min,
            temperature_max,
            temperature_mean,
            humidity_mean,
            dew_point_mean,
            pressure_min,
            pressure_max,
            pressure_mean,
            rain_mm,
            wind_gust_max_mph,
            solar_max_wm2,
            uv_max,
            ground_temperature_min,
            ground_temperature_max,
            ground_temperature_mean,
            observation_count,
            expected_observation_count,
            completeness_pct,
            quality_flags
        )
        VALUES(
            :day,
            :temperature_min,
            :temperature_max,
            :temperature_mean,
            :humidity_mean,
            :dew_point_mean,
            :pressure_min,
            :pressure_max,
            :pressure_mean,
            :rain_mm,
            :wind_gust_max_mph,
            :solar_max_wm2,
            :uv_max,
            :ground_temperature_min,
            :ground_temperature_max,
            :ground_temperature_mean,
            :observation_count,
            :expected_observation_count,
            :completeness_pct,
            :quality_flags
        )
        ON CONFLICT(day) DO UPDATE SET
            temperature_min=excluded.temperature_min,
            temperature_max=excluded.temperature_max,
            temperature_mean=excluded.temperature_mean,
            humidity_mean=excluded.humidity_mean,
            dew_point_mean=excluded.dew_point_mean,
            pressure_min=excluded.pressure_min,
            pressure_max=excluded.pressure_max,
            pressure_mean=excluded.pressure_mean,
            rain_mm=COALESCE(excluded.rain_mm, daily_summary.rain_mm),
            wind_gust_max_mph=excluded.wind_gust_max_mph,
            solar_max_wm2=excluded.solar_max_wm2,
            uv_max=excluded.uv_max,
            ground_temperature_min=
                excluded.ground_temperature_min,
            ground_temperature_max=
                excluded.ground_temperature_max,
            ground_temperature_mean=
                excluded.ground_temperature_mean,
            observation_count=excluded.observation_count,
            expected_observation_count=
                excluded.expected_observation_count,
            completeness_pct=excluded.completeness_pct,
            quality_flags=excluded.quality_flags
        """,
        summary,
    )


def weighted_monthly_mean(
    connection,
    month_text,
    column,
):
    row = connection.execute(
        f"""
        SELECT
            SUM({column} * observation_count)
                AS numerator,
            SUM(
                CASE
                    WHEN {column} IS NOT NULL
                    THEN observation_count
                    ELSE 0
                END
            ) AS denominator
        FROM daily_summary
        WHERE substr(day,1,7)=?
        """,
        (month_text,),
    ).fetchone()

    numerator = row["numerator"]
    denominator = row["denominator"]

    if numerator is None or not denominator:
        return None

    return numerator / denominator


def monthly_quality_flags(connection, month_text):
    flags = 0

    rows = connection.execute(
        """
        SELECT quality_flags
        FROM daily_summary
        WHERE substr(day,1,7)=?
        """,
        (month_text,),
    )

    for row in rows:
        flags |= int(row["quality_flags"] or 0)

    return flags


def build_monthly_summary(connection, month_text):
    year, month_number = map(
        int,
        month_text.split("-"),
    )

    expected_calendar_days = calendar.monthrange(
        year,
        month_number,
    )[1]

    row = connection.execute(
        """
        SELECT
            MIN(temperature_min) AS temperature_min,
            MAX(temperature_max) AS temperature_max,
            MIN(pressure_min) AS pressure_min,
            MAX(pressure_max) AS pressure_max,
            MAX(wind_gust_max_mph) AS wind_gust_max_mph,
            MAX(solar_max_wm2) AS solar_max_wm2,
            MAX(uv_max) AS uv_max,
            MIN(ground_temperature_min)
                AS ground_temperature_min,
            MAX(ground_temperature_max)
                AS ground_temperature_max,
            SUM(observation_count) AS observation_count,
            SUM(expected_observation_count)
                AS expected_observation_count,
            SUM(
                CASE
                    WHEN completeness_pct>=95.0
                    THEN 1 ELSE 0
                END
            ) AS complete_days,
            SUM(
                CASE
                    WHEN completeness_pct<95.0
                    THEN 1 ELSE 0
                END
            ) AS incomplete_days,
            COUNT(*) AS daily_rows,
            COUNT(rain_mm) AS rain_rows,
            SUM(rain_mm) AS rain_sum
        FROM daily_summary
        WHERE substr(day,1,7)=?
        """,
        (month_text,),
    ).fetchone()

    daily_rows = int(row["daily_rows"] or 0)

    if not daily_rows:
        raise RuntimeError(
            f"No daily_summary rows found for {month_text}"
        )

    observation_count = int(
        row["observation_count"] or 0
    )

    expected_observation_count = int(
        row["expected_observation_count"] or 0
    )

    completeness_pct = (
        100.0
        * observation_count
        / expected_observation_count
        if expected_observation_count
        else 0.0
    )

    rain_rows = int(row["rain_rows"] or 0)

    rain_mm = (
        row["rain_sum"]
        if daily_rows == expected_calendar_days
        and rain_rows == expected_calendar_days
        else None
    )

    return {
        "month": month_text,
        "temperature_min": round_value(
            row["temperature_min"]
        ),
        "temperature_max": round_value(
            row["temperature_max"]
        ),
        "temperature_mean": round_value(
            weighted_monthly_mean(
                connection,
                month_text,
                "temperature_mean",
            )
        ),
        "humidity_mean": round_value(
            weighted_monthly_mean(
                connection,
                month_text,
                "humidity_mean",
            )
        ),
        "dew_point_mean": round_value(
            weighted_monthly_mean(
                connection,
                month_text,
                "dew_point_mean",
            )
        ),
        "pressure_min": round_value(
            row["pressure_min"]
        ),
        "pressure_max": round_value(
            row["pressure_max"]
        ),
        "pressure_mean": round_value(
            weighted_monthly_mean(
                connection,
                month_text,
                "pressure_mean",
            )
        ),
        "rain_mm": round_value(rain_mm),
        "wind_gust_max_mph": round_value(
            row["wind_gust_max_mph"]
        ),
        "solar_max_wm2": round_value(
            row["solar_max_wm2"]
        ),
        "uv_max": round_value(
            row["uv_max"]
        ),
        "ground_temperature_min": round_value(
            row["ground_temperature_min"]
        ),
        "ground_temperature_max": round_value(
            row["ground_temperature_max"]
        ),
        "ground_temperature_mean": round_value(
            weighted_monthly_mean(
                connection,
                month_text,
                "ground_temperature_mean",
            )
        ),
        "observation_count": observation_count,
        "expected_observation_count":
            expected_observation_count,
        "completeness_pct": completeness_pct,
        "complete_days": int(
            row["complete_days"] or 0
        ),
        "incomplete_days": int(
            row["incomplete_days"] or 0
        ),
        "quality_flags": monthly_quality_flags(
            connection,
            month_text,
        ),
        "daily_rows": daily_rows,
        "expected_calendar_days":
            expected_calendar_days,
        "rain_days": rain_rows,
    }


def existing_monthly_summary(
    connection,
    month_text,
):
    return connection.execute(
        """
        SELECT *
        FROM monthly_summary
        WHERE month=?
        """,
        (month_text,),
    ).fetchone()


def upsert_monthly_summary(connection, summary):
    connection.execute(
        """
        INSERT INTO monthly_summary(
            month,
            temperature_min,
            temperature_max,
            temperature_mean,
            humidity_mean,
            dew_point_mean,
            pressure_min,
            pressure_max,
            pressure_mean,
            rain_mm,
            wind_gust_max_mph,
            solar_max_wm2,
            uv_max,
            ground_temperature_min,
            ground_temperature_max,
            ground_temperature_mean,
            observation_count,
            expected_observation_count,
            completeness_pct,
            complete_days,
            incomplete_days,
            quality_flags
        )
        VALUES(
            :month,
            :temperature_min,
            :temperature_max,
            :temperature_mean,
            :humidity_mean,
            :dew_point_mean,
            :pressure_min,
            :pressure_max,
            :pressure_mean,
            :rain_mm,
            :wind_gust_max_mph,
            :solar_max_wm2,
            :uv_max,
            :ground_temperature_min,
            :ground_temperature_max,
            :ground_temperature_mean,
            :observation_count,
            :expected_observation_count,
            :completeness_pct,
            :complete_days,
            :incomplete_days,
            :quality_flags
        )
        ON CONFLICT(month) DO UPDATE SET
            temperature_min=excluded.temperature_min,
            temperature_max=excluded.temperature_max,
            temperature_mean=excluded.temperature_mean,
            humidity_mean=excluded.humidity_mean,
            dew_point_mean=excluded.dew_point_mean,
            pressure_min=excluded.pressure_min,
            pressure_max=excluded.pressure_max,
            pressure_mean=excluded.pressure_mean,
            rain_mm=excluded.rain_mm,
            wind_gust_max_mph=excluded.wind_gust_max_mph,
            solar_max_wm2=excluded.solar_max_wm2,
            uv_max=excluded.uv_max,
            ground_temperature_min=
                excluded.ground_temperature_min,
            ground_temperature_max=
                excluded.ground_temperature_max,
            ground_temperature_mean=
                excluded.ground_temperature_mean,
            observation_count=excluded.observation_count,
            expected_observation_count=
                excluded.expected_observation_count,
            completeness_pct=excluded.completeness_pct,
            complete_days=excluded.complete_days,
            incomplete_days=excluded.incomplete_days,
            quality_flags=excluded.quality_flags
        """,
        summary,
    )


def comparable_daily(row):
    if row is None:
        return None

    return tuple(
        row[column]
        for column in (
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
        )
    )


def comparable_monthly(row):
    if row is None:
        return None

    return tuple(
        row[column]
        for column in (
            "month",
            "temperature_min",
            "temperature_max",
            "temperature_mean",
            "humidity_mean",
            "dew_point_mean",
            "pressure_min",
            "pressure_max",
            "pressure_mean",
            "rain_mm",
            "wind_gust_max_mph",
            "solar_max_wm2",
            "uv_max",
            "ground_temperature_min",
            "ground_temperature_max",
            "ground_temperature_mean",
            "observation_count",
            "expected_observation_count",
            "completeness_pct",
            "complete_days",
            "incomplete_days",
            "quality_flags",
        )
    )


def gap_report(connection, sensor_id, day, minimum_minutes=5):
    """Return (missing_minutes, [(start, end, minutes)]) of UTC minute gaps."""
    start = utc_epoch(day)
    present = {
        int(row[0])
        for row in connection.execute(
            """
            SELECT timestamp_utc FROM sensor_observation
            WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?
              AND value IS NOT NULL
            """,
            (sensor_id, start, start + 86400),
        )
    }
    gaps, run_start = [], None
    for minute in range(1440):
        missing = start + minute * 60 not in present
        if missing and run_start is None:
            run_start = minute
        if (not missing or minute == 1439) and run_start is not None:
            end = minute + 1 if missing else minute
            if end - run_start >= minimum_minutes:
                gaps.append((run_start, end, end - run_start))
            run_start = None
    return 1440 - len(present), gaps


def print_gap_report(missing, gaps):
    print("Gap report (temperature)")
    print("  missing minutes:", missing)
    for first, end, length in gaps[:12]:
        print(
            f"  gap {first // 60:02d}:{first % 60:02d}-"
            f"{end // 60:02d}:{end % 60:02d} UTC ({length} min)"
        )
    if len(gaps) > 12:
        print(f"  ... {len(gaps) - 12} more gaps")


def rain_change_warning(existing, summary):
    if existing is None or existing["rain_mm"] is None:
        return None
    new = summary["rain_mm"]
    old = float(existing["rain_mm"])
    if new is None or abs(float(new) - old) > 0.000001:
        return (
            f"WARNING: rain_mm for {summary['day']} changed "
            f"from {old} to {new}"
        )
    return None


def print_daily(summary, existed, changed):
    print("Daily summary")
    print("  day:", summary["day"])
    print(
        "  action:",
        "update" if existed else "insert",
    )
    print("  changed:", changed)
    print(
        "  observations:",
        summary["observation_count"],
        "/",
        summary["expected_observation_count"],
    )
    print(
        "  completeness:",
        f"{summary['completeness_pct']:.3f}%",
    )
    print(
        "  rain_mm:",
        summary["rain_mm"],
    )
    print(
        "  rain source timestamp:",
        summary["rain_updated_at"],
    )
    print(
        "  quality_flags:",
        summary["quality_flags"],
    )


def print_monthly(summary, existed, changed):
    print("Monthly summary")
    print("  month:", summary["month"])
    print(
        "  action:",
        "update" if existed else "insert",
    )
    print("  changed:", changed)
    print(
        "  daily rows:",
        summary["daily_rows"],
        "/",
        summary["expected_calendar_days"],
    )
    print(
        "  complete days:",
        summary["complete_days"],
    )
    print(
        "  incomplete days:",
        summary["incomplete_days"],
    )
    print(
        "  completeness:",
        f"{summary['completeness_pct']:.3f}%",
    )
    print(
        "  authoritative rain days:",
        summary["rain_days"],
    )
    print(
        "  rain_mm:",
        summary["rain_mm"],
    )
    print(
        "  quality_flags:",
        summary["quality_flags"],
    )


def main():
    args = parse_args()

    try:
        day = target_date(args.date)
        validate_target(
            day,
            args.allow_current_day,
        )

        if not 0 <= args.minimum_completeness <= 100:
            raise ValueError(
                "--minimum-completeness must be between 0 and 100"
            )

        connection = connect_database(args.db)

        try:
            validate_schema(connection)
            catalogue = sensor_catalogue(connection)

            day_text = day.isoformat()
            month_text = day_text[:7]

            existing_daily = existing_daily_summary(
                connection,
                day_text,
            )

            existing_monthly = existing_monthly_summary(
                connection,
                month_text,
            )

            connection.execute("BEGIN IMMEDIATE")

            daily = build_daily_summary(
                connection,
                catalogue,
                day,
                args.minimum_completeness,
            )

            upsert_daily_summary(
                connection,
                daily,
            )

            provenance_added = register_rainfall_provenance(
                connection,
                daily,
            )

            monthly = build_monthly_summary(
                connection,
                month_text,
            )

            upsert_monthly_summary(
                connection,
                monthly,
            )

            stored_daily = existing_daily_summary(
                connection,
                day_text,
            )

            stored_monthly = existing_monthly_summary(
                connection,
                month_text,
            )

            daily_changed = (
                comparable_daily(existing_daily)
                != comparable_daily(stored_daily)
            )

            monthly_changed = (
                comparable_monthly(existing_monthly)
                != comparable_monthly(stored_monthly)
            )

            # Bulk re-finalising can skip the slow whole-database check.
            quick_check = "ok" if os.environ.get("HWS_SKIP_QUICK_CHECK") == "1" else connection.execute(
                "PRAGMA quick_check"
            ).fetchone()[0]

            if quick_check != "ok":
                raise RuntimeError(
                    f"SQLite quick_check failed: {quick_check}"
                )

            print(
                "Mode:",
                "DRY RUN" if args.dry_run else "COMMIT",
            )
            print("Database:", args.db)
            print("Target UTC day:", day_text)
            print()

            print_daily(
                daily,
                existing_daily is not None,
                daily_changed,
            )

            warning = rain_change_warning(existing_daily, daily)
            if warning:
                print(warning)

            print()
            print_gap_report(
                *gap_report(connection, catalogue["temperature"], day)
            )

            print()

            print_monthly(
                monthly,
                existing_monthly is not None,
                monthly_changed,
            )

            print()
            print("SQLite quick_check:", quick_check)

            if args.dry_run:
                connection.rollback()
                print(
                    "Result: rolled back; "
                    "database writes committed: 0"
                )
            else:
                connection.commit()
                print("Result: committed successfully")

        except BaseException:
            connection.rollback()
            raise

        finally:
            connection.close()

        return 0

    except Exception as error:
        print(
            f"ERROR: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
