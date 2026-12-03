#!/usr/bin/env python3

"""
Conservative Meteobridge rainfall backfill for 2023-2025.

Source eras:
    2011-12 through 2022-12:
        Weather Display. This script never modifies that period.

    2023-01-01 through 2025-12-31:
        Meteobridge rain0total minute observations.

    2026 onward:
        Live weather_daily.rain_today_mm. This script never modifies
        that period.

Method:
    * Sum Meteobridge rain0total observations for each UTC calendar day.
    * Remove five explicitly validated duplicate aggregate injections.
    * Accept days with at least 1,200 rain0total observations.
    * Leave 19 explicitly reviewed/low-coverage dates unresolved.
    * Store zero for sufficiently covered dry days.
    * Recalculate monthly_summary.rain_mm only when every calendar day
      in the month has a known daily rainfall value.
    * Preserve all non-rain daily and monthly summary columns.

Safety:
    * Dry-run is the default.
    * --commit is required to persist changes.
    * Runs inside one IMMEDIATE transaction.
    * Rolls back if any validation fails.
    * Does not modify sensor_observation.
    * Does not modify Weather Display history before 2023.
    * Does not modify live rainfall from 2026 onward.
"""

import argparse
import calendar
import datetime as dt
import sqlite3
import sys
from pathlib import Path


DEFAULT_DB = Path("/mnt/weathercam/data/harpenden_weather.db")

START_DAY = "2023-01-01"
END_DAY = "2025-12-31"

START_EPOCH = 1672531200
END_EXCLUSIVE_EPOCH = 1767225600

RAIN_TOTAL_SENSOR_ID = 12

MINIMUM_RAIN_SAMPLES = 1200

EXPECTED_CALENDAR_DAYS = 1096
EXPECTED_ACCEPTED_DAYS = 1077
EXPECTED_UNRESOLVED_DAYS = 19
EXPECTED_ACCEPTED_RAIN_MM = 2171.15

EXPECTED_YEAR_RESULTS = {
    "2023": {
        "days": 365,
        "known": 353,
        "unknown": 12,
        "accepted_rain_mm": 833.55,
        "complete_rain_months": 5,
        "unresolved_rain_months": 7,
    },
    "2024": {
        "days": 366,
        "known": 362,
        "unknown": 4,
        "accepted_rain_mm": 788.60,
        "complete_rain_months": 9,
        "unresolved_rain_months": 3,
    },
    "2025": {
        "days": 365,
        "known": 362,
        "unknown": 3,
        "accepted_rain_mm": 549.00,
        "complete_rain_months": 11,
        "unresolved_rain_months": 1,
    },
}

DUPLICATE_INJECTIONS = {
    "2023-01-06 21:00:00": {
        "value": 1.3,
        "day": "2023-01-06",
        "expected_reconstructed": 1.3,
    },
    "2023-01-14 19:00:00": {
        "value": 23.3,
        "day": "2023-01-14",
        "expected_reconstructed": 23.1,
    },
    "2023-01-16 08:00:00": {
        "value": 5.5,
        "day": "2023-01-16",
        "expected_reconstructed": 5.7,
    },
    "2023-02-22 21:00:00": {
        "value": 2.5,
        "day": "2023-02-22",
        "expected_reconstructed": 2.5,
    },
    "2023-03-16 15:00:00": {
        "value": 2.0,
        "day": "2023-03-16",
        "expected_reconstructed": 2.0,
    },
}

UNRESOLVED_DATES = {
    "2023-01-01": "Meteobridge/Weather Display boundary day",
    "2023-01-07": "Low rain-stream coverage",
    "2023-01-08": "Low rain-stream coverage",
    "2023-01-09": "Very low coverage and two large records",
    "2023-03-06": "Low coverage; observed zero does not prove dry day",
    "2023-03-07": "Low coverage; observed zero does not prove dry day",
    "2023-04-04": "Low coverage; observed zero does not prove dry day",
    "2023-05-10": "Low coverage; observed zero does not prove dry day",
    "2023-08-16": (
        "Anomalous 25.6 mm single minute with no rain-rate support"
    ),
    "2023-09-16": "Low coverage; observed zero does not prove dry day",
    "2023-09-17": "Low coverage during recorded rainfall",
    "2023-12-03": "Low coverage during recorded rainfall",
    "2024-03-10": "Low coverage during recorded rainfall",
    "2024-09-26": "Low coverage during recorded rainfall",
    "2024-09-27": "Low coverage; observed zero does not prove dry day",
    "2024-12-27": "Low coverage during recorded rainfall",
    "2025-09-05": "Low coverage; observed zero does not prove dry day",
    "2025-09-06": "Low coverage; observed zero does not prove dry day",
    "2025-09-07": "Low coverage; observed zero does not prove dry day",
}

EXPECTED_CORRECTED_VALUES = {
    "2023-01-06": 1.3,
    "2023-01-14": 23.1,
    "2023-01-16": 5.7,
    "2023-02-22": 2.5,
    "2023-03-16": 2.0,
}


class ValidationError(RuntimeError):
    pass


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Backfill validated Meteobridge daily rainfall for "
            "2023-2025. Dry-run is the default."
        )
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="Target SQLite database",
    )

    parser.add_argument(
        "--commit",
        action="store_true",
        help="Commit the validated changes",
    )

    parser.add_argument(
        "--show-unresolved",
        action="store_true",
        help="Print all unresolved dates and reasons",
    )

    parser.add_argument(
        "--show-months",
        action="store_true",
        help="Print every reconstructed monthly rainfall value",
    )

    return parser.parse_args()


def connect_database(path):
    if not path.is_file():
        raise FileNotFoundError(f"Database not found: {path}")

    connection = sqlite3.connect(
        str(path),
        timeout=120,
    )

    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=120000")

    return connection


def validate_schema(connection):
    required_tables = {
        "sensor",
        "sensor_observation",
        "daily_summary",
        "monthly_summary",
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
        raise ValidationError(
            "Missing required tables: "
            + ", ".join(sorted(missing))
        )

    row = connection.execute(
        """
        SELECT
            id,
            station_id,
            code,
            measurement
        FROM sensor
        WHERE id=?
        """,
        (RAIN_TOTAL_SENSOR_ID,),
    ).fetchone()

    if not row:
        raise ValidationError(
            f"Sensor ID {RAIN_TOTAL_SENSOR_ID} is missing"
        )

    if (
        row["station_id"] != 0
        or row["code"] != "rain0total"
        or row["measurement"] != "rain_total"
    ):
        raise ValidationError(
            "Sensor ID 12 does not match the validated Davis "
            "rain0total mapping"
        )

    daily_count = connection.execute(
        """
        SELECT COUNT(*)
        FROM daily_summary
        WHERE day BETWEEN ? AND ?
        """,
        (START_DAY, END_DAY),
    ).fetchone()[0]

    if daily_count != EXPECTED_CALENDAR_DAYS:
        raise ValidationError(
            f"Expected {EXPECTED_CALENDAR_DAYS} daily_summary rows "
            f"for 2023-2025, found {daily_count}"
        )


def utc_epoch(text):
    return int(
        dt.datetime.fromisoformat(
            text.replace(" ", "T")
        ).replace(
            tzinfo=dt.timezone.utc
        ).timestamp()
    )


def build_rainfall_candidates(connection):
    exclusions = {
        utc_epoch(timestamp): details
        for timestamp, details in DUPLICATE_INJECTIONS.items()
    }

    rows = connection.execute(
        """
        SELECT
            timestamp_utc,
            value
        FROM sensor_observation
        WHERE sensor_id=?
          AND timestamp_utc>=?
          AND timestamp_utc<?
          AND value IS NOT NULL
        ORDER BY timestamp_utc
        """,
        (
            RAIN_TOTAL_SENSOR_ID,
            START_EPOCH,
            END_EXCLUSIVE_EPOCH,
        ),
    )

    daily = {}

    for row in rows:
        timestamp = int(row["timestamp_utc"])
        value = float(row["value"])

        if value < 0:
            raise ValidationError(
                "Negative rain0total value found at "
                f"{dt.datetime.fromtimestamp(timestamp, dt.timezone.utc)}: "
                f"{value}"
            )

        day = dt.datetime.fromtimestamp(
            timestamp,
            dt.timezone.utc,
        ).date().isoformat()

        item = daily.setdefault(
            day,
            {
                "samples": 0,
                "wet_minutes": 0,
                "raw_rain_mm": 0.0,
                "reconstructed_rain_mm": 0.0,
                "excluded_rain_mm": 0.0,
                "excluded_rows": 0,
            },
        )

        item["samples"] += 1
        item["raw_rain_mm"] += value

        if value > 0:
            item["wet_minutes"] += 1

        if timestamp in exclusions:
            expected = exclusions[timestamp]["value"]

            if abs(value - expected) > 0.001:
                raise ValidationError(
                    "Validated duplicate value changed at "
                    f"{timestamp}: expected {expected}, found {value}"
                )

            item["excluded_rain_mm"] += value
            item["excluded_rows"] += 1

        else:
            item["reconstructed_rain_mm"] += value

    return daily


def calendar_days():
    day = dt.date.fromisoformat(START_DAY)
    end = dt.date.fromisoformat(END_DAY)

    while day <= end:
        yield day.isoformat()
        day += dt.timedelta(days=1)


def classify_candidates(daily):
    accepted = {}
    classifications = {}

    for day in calendar_days():
        item = daily.get(day)

        if day in UNRESOLVED_DATES:
            classifications[day] = {
                "classification": "UNRESOLVED",
                "reason": UNRESOLVED_DATES[day],
                "samples": item["samples"] if item else 0,
                "rain_mm": None,
            }
            continue

        if item is None:
            classifications[day] = {
                "classification": "UNRESOLVED",
                "reason": "No rain0total observations",
                "samples": 0,
                "rain_mm": None,
            }
            continue

        if item["samples"] < MINIMUM_RAIN_SAMPLES:
            classifications[day] = {
                "classification": "UNRESOLVED",
                "reason": (
                    "Rain-stream coverage below "
                    f"{MINIMUM_RAIN_SAMPLES} samples"
                ),
                "samples": item["samples"],
                "rain_mm": None,
            }
            continue

        rain_mm = round(
            item["reconstructed_rain_mm"],
            2,
        )

        if item["excluded_rows"]:
            classification = "CORRECTED_DUPLICATE"
        elif rain_mm == 0:
            classification = "DRY"
        elif day < "2023-04-01":
            classification = "MEDIUM_PRE_RATE"
        else:
            classification = "HIGH"

        accepted[day] = rain_mm

        classifications[day] = {
            "classification": classification,
            "reason": None,
            "samples": item["samples"],
            "rain_mm": rain_mm,
            "raw_rain_mm": round(item["raw_rain_mm"], 2),
            "excluded_rain_mm": round(
                item["excluded_rain_mm"],
                2,
            ),
        }

    return accepted, classifications


def validate_candidate_set(accepted, classifications):
    unresolved = {
        day
        for day, item in classifications.items()
        if item["classification"] == "UNRESOLVED"
    }

    if len(accepted) != EXPECTED_ACCEPTED_DAYS:
        raise ValidationError(
            f"Expected {EXPECTED_ACCEPTED_DAYS} accepted days, "
            f"found {len(accepted)}"
        )

    if len(unresolved) != EXPECTED_UNRESOLVED_DAYS:
        raise ValidationError(
            f"Expected {EXPECTED_UNRESOLVED_DAYS} unresolved days, "
            f"found {len(unresolved)}"
        )

    expected_unresolved = set(UNRESOLVED_DATES)

    if unresolved != expected_unresolved:
        missing = sorted(expected_unresolved - unresolved)
        unexpected = sorted(unresolved - expected_unresolved)

        raise ValidationError(
            "Unresolved set differs from validated set. "
            f"Missing={missing}; unexpected={unexpected}"
        )

    total = round(sum(accepted.values()), 2)

    if abs(total - EXPECTED_ACCEPTED_RAIN_MM) > 0.001:
        raise ValidationError(
            f"Expected accepted rainfall "
            f"{EXPECTED_ACCEPTED_RAIN_MM:.2f} mm, found {total:.2f} mm"
        )

    for day, expected in EXPECTED_CORRECTED_VALUES.items():
        actual = accepted.get(day)

        if actual is None or abs(actual - expected) > 0.001:
            raise ValidationError(
                f"Corrected rainfall mismatch for {day}: "
                f"expected {expected}, found {actual}"
            )


def capture_untouched_checksums(connection):
    return {
        "pre_2023": connection.execute(
            """
            SELECT
                COUNT(*) AS rows,
                ROUND(SUM(COALESCE(rain_mm,0)),6) AS rain_sum,
                SUM(observation_count) AS observation_sum,
                SUM(quality_flags) AS quality_sum
            FROM daily_summary
            WHERE day<'2023-01-01'
            """
        ).fetchone(),
        "post_2025": connection.execute(
            """
            SELECT
                COUNT(*) AS rows,
                ROUND(SUM(COALESCE(rain_mm,0)),6) AS rain_sum,
                SUM(observation_count) AS observation_sum,
                SUM(quality_flags) AS quality_sum
            FROM daily_summary
            WHERE day>'2025-12-31'
            """
        ).fetchone(),
        "sensor_observation": connection.execute(
            """
            SELECT
                COUNT(*) AS rows,
                MIN(timestamp_utc) AS first_timestamp,
                MAX(timestamp_utc) AS last_timestamp
            FROM sensor_observation
            """
        ).fetchone(),
    }


def row_tuple(row):
    return tuple(row) if row is not None else None


def update_daily_rainfall(
    connection,
    accepted,
    unresolved_dates,
):
    before_changes = connection.total_changes

    connection.executemany(
        """
        UPDATE daily_summary
        SET rain_mm=?
        WHERE day=?
        """,
        (
            (rain_mm, day)
            for day, rain_mm in sorted(accepted.items())
        ),
    )

    accepted_changes = (
        connection.total_changes - before_changes
    )

    before_null_changes = connection.total_changes

    connection.executemany(
        """
        UPDATE daily_summary
        SET rain_mm=NULL
        WHERE day=?
        """,
        (
            (day,)
            for day in sorted(unresolved_dates)
        ),
    )

    unresolved_changes = (
        connection.total_changes - before_null_changes
    )

    return accepted_changes, unresolved_changes


def validate_daily_database(connection):
    overall = connection.execute(
        """
        SELECT
            COUNT(*) AS days,
            SUM(CASE
                WHEN rain_mm IS NOT NULL THEN 1 ELSE 0
            END) AS known,
            SUM(CASE
                WHEN rain_mm IS NULL THEN 1 ELSE 0
            END) AS unknown,
            ROUND(SUM(rain_mm),2) AS rain_sum
        FROM daily_summary
        WHERE day BETWEEN ? AND ?
        """,
        (START_DAY, END_DAY),
    ).fetchone()

    if overall["days"] != EXPECTED_CALENDAR_DAYS:
        raise ValidationError(
            f"Daily database validation: expected "
            f"{EXPECTED_CALENDAR_DAYS} days, found {overall['days']}"
        )

    if overall["known"] != EXPECTED_ACCEPTED_DAYS:
        raise ValidationError(
            f"Daily database validation: expected "
            f"{EXPECTED_ACCEPTED_DAYS} known days, "
            f"found {overall['known']}"
        )

    if overall["unknown"] != EXPECTED_UNRESOLVED_DAYS:
        raise ValidationError(
            f"Daily database validation: expected "
            f"{EXPECTED_UNRESOLVED_DAYS} unknown days, "
            f"found {overall['unknown']}"
        )

    if abs(
        float(overall["rain_sum"])
        - EXPECTED_ACCEPTED_RAIN_MM
    ) > 0.001:
        raise ValidationError(
            f"Daily database rainfall total mismatch: "
            f"{overall['rain_sum']}"
        )

    year_rows = connection.execute(
        """
        SELECT
            substr(day,1,4) AS year,
            COUNT(*) AS days,
            SUM(CASE
                WHEN rain_mm IS NOT NULL THEN 1 ELSE 0
            END) AS known,
            SUM(CASE
                WHEN rain_mm IS NULL THEN 1 ELSE 0
            END) AS unknown,
            ROUND(SUM(rain_mm),2) AS rain_sum
        FROM daily_summary
        WHERE day BETWEEN ? AND ?
        GROUP BY substr(day,1,4)
        ORDER BY year
        """,
        (START_DAY, END_DAY),
    ).fetchall()

    found_years = set()

    for row in year_rows:
        year = row["year"]
        found_years.add(year)
        expected = EXPECTED_YEAR_RESULTS[year]

        if row["days"] != expected["days"]:
            raise ValidationError(
                f"{year}: expected {expected['days']} days, "
                f"found {row['days']}"
            )

        if row["known"] != expected["known"]:
            raise ValidationError(
                f"{year}: expected {expected['known']} known rain days, "
                f"found {row['known']}"
            )

        if row["unknown"] != expected["unknown"]:
            raise ValidationError(
                f"{year}: expected {expected['unknown']} unknown rain days, "
                f"found {row['unknown']}"
            )

        if abs(
            float(row["rain_sum"])
            - expected["accepted_rain_mm"]
        ) > 0.001:
            raise ValidationError(
                f"{year}: expected accepted rainfall "
                f"{expected['accepted_rain_mm']:.2f}, "
                f"found {row['rain_sum']}"
            )

    if found_years != set(EXPECTED_YEAR_RESULTS):
        raise ValidationError(
            f"Unexpected year set: {sorted(found_years)}"
        )

    unresolved_rows = connection.execute(
        """
        SELECT day
        FROM daily_summary
        WHERE day BETWEEN ? AND ?
          AND rain_mm IS NULL
        ORDER BY day
        """,
        (START_DAY, END_DAY),
    ).fetchall()

    unresolved = {row["day"] for row in unresolved_rows}

    if unresolved != set(UNRESOLVED_DATES):
        raise ValidationError(
            "Database unresolved dates differ from validated set"
        )

    return overall, year_rows


def rebuild_monthly_rainfall(connection):
    month = dt.date(2023, 1, 1)
    final_month = dt.date(2025, 12, 1)

    results = []

    while month <= final_month:
        month_text = month.strftime("%Y-%m")
        expected_days = calendar.monthrange(
            month.year,
            month.month,
        )[1]

        row = connection.execute(
            """
            SELECT
                COUNT(*) AS daily_rows,
                COUNT(rain_mm) AS known_rain_days,
                SUM(rain_mm) AS rain_sum
            FROM daily_summary
            WHERE substr(day,1,7)=?
            """,
            (month_text,),
        ).fetchone()

        daily_rows = int(row["daily_rows"] or 0)
        known_rain_days = int(row["known_rain_days"] or 0)

        if daily_rows != expected_days:
            raise ValidationError(
                f"{month_text}: expected {expected_days} daily rows, "
                f"found {daily_rows}"
            )

        rain_mm = (
            round(float(row["rain_sum"]), 2)
            if known_rain_days == expected_days
            and row["rain_sum"] is not None
            else None
        )

        cursor = connection.execute(
            """
            UPDATE monthly_summary
            SET rain_mm=?
            WHERE month=?
            """,
            (rain_mm, month_text),
        )

        if cursor.rowcount != 1:
            raise ValidationError(
                f"{month_text}: monthly_summary row missing"
            )

        results.append(
            {
                "month": month_text,
                "rain_mm": rain_mm,
                "daily_rows": daily_rows,
                "known_rain_days": known_rain_days,
                "expected_days": expected_days,
            }
        )

        if month.month == 12:
            month = dt.date(
                month.year + 1,
                1,
                1,
            )
        else:
            month = dt.date(
                month.year,
                month.month + 1,
                1,
            )

    return results


def validate_monthly_database(connection):
    rows = connection.execute(
        """
        SELECT
            substr(month,1,4) AS year,
            COUNT(*) AS months,
            SUM(CASE
                WHEN rain_mm IS NOT NULL THEN 1 ELSE 0
            END) AS complete_rain_months,
            SUM(CASE
                WHEN rain_mm IS NULL THEN 1 ELSE 0
            END) AS unresolved_rain_months,
            ROUND(SUM(rain_mm),2) AS complete_month_rain_sum
        FROM monthly_summary
        WHERE month BETWEEN '2023-01' AND '2025-12'
        GROUP BY substr(month,1,4)
        ORDER BY year
        """
    ).fetchall()

    if len(rows) != 3:
        raise ValidationError(
            f"Expected three monthly year groups, found {len(rows)}"
        )

    for row in rows:
        year = row["year"]
        expected = EXPECTED_YEAR_RESULTS[year]

        if row["months"] != 12:
            raise ValidationError(
                f"{year}: expected 12 monthly rows, "
                f"found {row['months']}"
            )

        if (
            row["complete_rain_months"]
            != expected["complete_rain_months"]
        ):
            raise ValidationError(
                f"{year}: expected "
                f"{expected['complete_rain_months']} complete rain months, "
                f"found {row['complete_rain_months']}"
            )

        if (
            row["unresolved_rain_months"]
            != expected["unresolved_rain_months"]
        ):
            raise ValidationError(
                f"{year}: expected "
                f"{expected['unresolved_rain_months']} unresolved months, "
                f"found {row['unresolved_rain_months']}"
            )

    expected_null_months = {
        "2023-01",
        "2023-03",
        "2023-04",
        "2023-05",
        "2023-08",
        "2023-09",
        "2023-12",
        "2024-03",
        "2024-09",
        "2024-12",
        "2025-09",
    }

    found_null_months = {
        row["month"]
        for row in connection.execute(
            """
            SELECT month
            FROM monthly_summary
            WHERE month BETWEEN '2023-01' AND '2025-12'
              AND rain_mm IS NULL
            """
        )
    }

    if found_null_months != expected_null_months:
        raise ValidationError(
            "Unresolved monthly rainfall set differs from validation. "
            f"Found={sorted(found_null_months)}"
        )

    return rows


def validate_untouched_checksums(connection, before):
    after = capture_untouched_checksums(connection)

    for name in before:
        if row_tuple(before[name]) != row_tuple(after[name]):
            raise ValidationError(
                f"Untouched dataset changed: {name}"
            )


def print_candidate_summary(classifications):
    counts = {}

    for item in classifications.values():
        classification = item["classification"]
        counts[classification] = (
            counts.get(classification, 0) + 1
        )

    print("Candidate classifications")

    for name in sorted(counts):
        print(f"  {name:22} {counts[name]:4}")

    print()


def print_year_results(year_rows):
    print("Daily rainfall validation by year")
    print(
        "  year  days  known  unknown  accepted_rain_mm"
    )

    for row in year_rows:
        print(
            f"  {row['year']}  "
            f"{row['days']:4}  "
            f"{row['known']:5}  "
            f"{row['unknown']:7}  "
            f"{float(row['rain_sum']):16.2f}"
        )

    print()


def print_month_results(month_rows):
    print("Monthly rainfall validation by year")
    print(
        "  year  months  complete  unresolved"
    )

    for row in month_rows:
        print(
            f"  {row['year']}  "
            f"{row['months']:6}  "
            f"{row['complete_rain_months']:8}  "
            f"{row['unresolved_rain_months']:10}"
        )

    print()


def main():
    args = parse_args()

    try:
        connection = connect_database(args.db)

        try:
            validate_schema(connection)

            candidates = build_rainfall_candidates(
                connection
            )

            accepted, classifications = (
                classify_candidates(candidates)
            )

            validate_candidate_set(
                accepted,
                classifications,
            )

            before_checksums = (
                capture_untouched_checksums(connection)
            )

            connection.execute("BEGIN IMMEDIATE")

            accepted_changes, unresolved_changes = (
                update_daily_rainfall(
                    connection,
                    accepted,
                    set(UNRESOLVED_DATES),
                )
            )

            daily_overall, year_rows = (
                validate_daily_database(connection)
            )

            monthly_details = rebuild_monthly_rainfall(
                connection
            )

            month_rows = validate_monthly_database(
                connection
            )

            validate_untouched_checksums(
                connection,
                before_checksums,
            )

            quick_check = connection.execute(
                "PRAGMA quick_check"
            ).fetchone()[0]

            if quick_check != "ok":
                raise ValidationError(
                    f"SQLite quick_check failed: {quick_check}"
                )

            print(
                "Mode:",
                "COMMIT" if args.commit else "DRY RUN",
            )
            print("Database:", args.db)
            print(
                "Period:",
                START_DAY,
                "through",
                END_DAY,
            )
            print(
                "Rain source sensor:",
                f"{RAIN_TOTAL_SENSOR_ID} / rain0total",
            )
            print()

            print_candidate_summary(classifications)

            print(
                "Accepted daily rainfall rows:",
                len(accepted),
            )
            print(
                "Unresolved daily rainfall rows:",
                len(UNRESOLVED_DATES),
            )
            print(
                "Accepted rainfall total:",
                f"{sum(accepted.values()):.2f} mm",
            )
            print(
                "Daily UPDATE executions:",
                accepted_changes,
                "accepted +",
                unresolved_changes,
                "unresolved",
            )
            print()

            print_year_results(year_rows)
            print_month_results(month_rows)

            print(
                "Monthly rows recalculated:",
                len(monthly_details),
            )
            print("SQLite quick_check:", quick_check)
            print(
                "Untouched periods and sensor observations:",
                "unchanged",
            )

            if args.show_unresolved:
                print()
                print("Unresolved daily rainfall")

                for day in sorted(UNRESOLVED_DATES):
                    details = classifications[day]

                    print(
                        f"  {day}  "
                        f"samples={details['samples']:4}  "
                        f"{UNRESOLVED_DATES[day]}"
                    )

            if args.show_months:
                print()
                print("Monthly rainfall")

                for item in monthly_details:
                    rain = (
                        f"{item['rain_mm']:.2f}"
                        if item["rain_mm"] is not None
                        else "NULL"
                    )

                    print(
                        f"  {item['month']}  "
                        f"known={item['known_rain_days']:2}/"
                        f"{item['expected_days']:2}  "
                        f"rain_mm={rain}"
                    )

            print()

            if args.commit:
                connection.commit()
                print(
                    "Result: committed successfully"
                )
            else:
                connection.rollback()
                print(
                    "Result: rolled back; "
                    "database writes committed: 0"
                )

            return 0

        except BaseException:
            connection.rollback()
            raise

        finally:
            connection.close()

    except Exception as error:
        print(
            f"ERROR: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
