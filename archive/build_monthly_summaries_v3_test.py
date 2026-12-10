#!/usr/bin/env python3

import argparse
import sqlite3
import calendar


def weighted_mean(conn, month, column):
    numerator, denominator = conn.execute(
        f"""
        SELECT
            SUM({column} * observation_count),
            SUM(
                CASE
                    WHEN {column} IS NOT NULL
                    THEN observation_count
                    ELSE 0
                END
            )
        FROM daily_summary
        WHERE substr(day,1,7)=?
        """,
        (month,),
    ).fetchone()

    if numerator is None or not denominator:
        return None

    return numerator / denominator


def monthly_flags(conn, month):
    flags = 0

    rows = conn.execute(
        """
        SELECT quality_flags
        FROM daily_summary
        WHERE substr(day,1,7)=?
        """,
        (month,),
    )

    for (value,) in rows:
        flags |= int(value or 0)

    return flags


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    parser.add_argument(
        "--start-month",
        default="2023-01",
    )
    args = parser.parse_args()

    conn = sqlite3.connect(args.database)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")

    months = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT substr(day,1,7)
            FROM daily_summary
            WHERE substr(day,1,7)>=?
            ORDER BY 1
            """,
            (args.start_month,),
        )
    ]

    insert_sql = """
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
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """

    inserted = 0

    try:
        with conn:
            for month in months:
                row = conn.execute(
                    """
                    SELECT
                        MIN(temperature_min),
                        MAX(temperature_max),
                        MIN(pressure_min),
                        MAX(pressure_max),
                        MAX(wind_gust_max_mph),
                        MAX(solar_max_wm2),
                        MAX(uv_max),
                        MIN(ground_temperature_min),
                        MAX(ground_temperature_max),
                        SUM(observation_count),
                        SUM(expected_observation_count),
                        SUM(
                            CASE
                                WHEN completeness_pct>=95.0
                                THEN 1 ELSE 0
                            END
                        ),
                        SUM(
                            CASE
                                WHEN completeness_pct<95.0
                                THEN 1 ELSE 0
                            END
                        ),
                        COUNT(*),
                        COUNT(rain_mm),
                        SUM(rain_mm)
                    FROM daily_summary
                    WHERE substr(day,1,7)=?
                    """,
                    (month,),
                ).fetchone()

                (
                    temperature_min,
                    temperature_max,
                    pressure_min,
                    pressure_max,
                    wind_gust_max,
                    solar_max,
                    uv_max,
                    ground_min,
                    ground_max,
                    observations,
                    expected,
                    complete_days,
                    incomplete_days,
                    daily_rows,
                    rain_rows,
                    rain_sum,
                ) = row

                temperature_mean = weighted_mean(
                    conn, month, "temperature_mean"
                )

                humidity_mean = weighted_mean(
                    conn, month, "humidity_mean"
                )

                dew_point_mean = weighted_mean(
                    conn, month, "dew_point_mean"
                )

                pressure_mean = weighted_mean(
                    conn, month, "pressure_mean"
                )

                ground_mean = weighted_mean(
                    conn,
                    month,
                    "ground_temperature_mean",
                )

                completeness = (
                    100.0 * observations / expected
                    if expected
                    else 0.0
                )

                # Monthly rainfall is only authoritative when every
                # daily row has an authoritative daily rainfall value.
                year, month_number = map(int, month.split("-"))

                expected_days_in_month = calendar.monthrange(
                    year,
                    month_number,
                )[1]

                rain_mm = (
                    rain_sum
                    if daily_rows == expected_days_in_month
                    and rain_rows == expected_days_in_month
                    else None
                )

                quality_flags = monthly_flags(
                    conn,
                    month,
                )

                conn.execute(
                    insert_sql,
                    (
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
                        wind_gust_max,
                        solar_max,
                        uv_max,
                        ground_min,
                        ground_max,
                        ground_mean,
                        observations,
                        expected,
                        completeness,
                        complete_days,
                        incomplete_days,
                        quality_flags,
                    ),
                )

                inserted += 1

                print(
                    month,
                    f"days={daily_rows}",
                    f"complete={complete_days}",
                    f"incomplete={incomplete_days}",
                    f"completeness={completeness:.3f}",
                    f"rain_days={rain_rows}",
                    f"rain={rain_mm}",
                )

    finally:
        conn.close()

    print("Inserted monthly summaries:", inserted)


if __name__ == "__main__":
    main()
