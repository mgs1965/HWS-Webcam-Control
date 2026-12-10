#!/usr/bin/env python3

import argparse
import csv
import sqlite3

PARTIAL_OBSERVATION = 128

def number(value):
    if value in ("", None, "None"):
        return None
    return float(value)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--csv", required=True)
    args = parser.parse_args()

    rows = []

    with open(args.csv, newline="") as handle:
        for r in csv.DictReader(handle):
            completeness = float(r["completeness_pct"])
            flags = int(r["quality_flags"] or 0)

            if completeness < 95.0:
                flags |= PARTIAL_OBSERVATION

            rows.append((
                r["day"],
                number(r["temperature_min"]),
                number(r["temperature_max"]),
                number(r["temperature_mean"]),
                number(r["humidity_mean"]),
                number(r["dew_point_mean"]),
                number(r["pressure_min"]),
                number(r["pressure_max"]),
                number(r["pressure_mean"]),
                number(r["rain_mm"]),
                number(r["wind_gust_max_mph"]),
                number(r["solar_max_wm2"]),
                number(r["uv_max"]),
                number(r["ground_temperature_min"]),
                number(r["ground_temperature_max"]),
                number(r["ground_temperature_mean"]),
                int(r["observation_count"]),
                int(r["expected_observation_count"]),
                completeness,
                flags,
            ))

    db = sqlite3.connect(args.db)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")

    before = db.execute(
        "SELECT COUNT(*) FROM daily_summary"
    ).fetchone()[0]

    try:
        with db:
            db.executemany(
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
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )
    finally:
        after = db.execute(
            "SELECT COUNT(*) FROM daily_summary"
        ).fetchone()[0]
        db.close()

    print("CSV rows:", len(rows))
    print("Before:", before)
    print("After:", after)
    print("Added:", after - before)

if __name__ == "__main__":
    main()
