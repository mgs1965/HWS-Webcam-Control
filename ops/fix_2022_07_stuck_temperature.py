#!/usr/bin/env python3
"""One-off repair: remove the stuck-sensor readings of 1-5 July 2022.

The Davis temperature sensor was stuck at 54.5 C / 93 % humidity from
2022-07-01 08:22 to 2022-07-05 16:44 UTC (5,907 minutes), plus one 0.0 / 0.0
reading at 2022-07-05 17:15. They distorted the daily, monthly and annual
summaries and the all-time records.

Dry run by default (everything is rolled back). With --apply it:
  1. writes the affected rows to <backup-dir>/*.csv,
  2. sets temperature, humidity and heat index to NULL for those minutes,
  3. rebuilds the daily rows for the affected local days, the July 2022 monthly
     row (with the finaliser's own builder) and the temperature/humidity/dew
     columns of the 2022 annual row.

  python3 ops/fix_2022_07_stuck_temperature.py --db /mnt/weathercam/data/harpenden_weather.db [--apply]
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

DAYS = ["2022-07-0%d" % d for d in range(1, 6)]
BAD = (
    "(temperature_c>45 AND timestamp_utc BETWEEN 1656663720 AND 1657039440)"
    " OR (timestamp_utc=1657041300 AND temperature_c=0 AND humidity_percent=0)"
)
DAILY_SQL = """INSERT OR REPLACE INTO daily_summary SELECT ?,min(temperature_c),max(temperature_c),avg(temperature_c),
avg(humidity_percent),avg(dew_point_c),min(pressure_hpa),max(pressure_hpa),avg(pressure_hpa),sum(rain_interval_mm),
max(wind_gust_mph),max(solar_radiation_wm2),max(uv_index),min(ground_temperature_c),max(ground_temperature_c),
avg(ground_temperature_c),count(*),?,round(100.0*count(*)/?,3),max(quality_flags)
FROM observation WHERE substr(timestamp_local,1,10)=?"""


def dump(db, sql, params, path):
    cur = db.execute(sql, params)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c[0] for c in cur.description])
        w.writerows(cur.fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--finaliser-dir", type=Path, default=Path("/mnt/weathercam/app/current/meteobridge/tools"))
    ap.add_argument("--backup-dir", type=Path, default=Path("/mnt/weathercam/backups/fix-2022-07-stuck-sensor"))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    sys.path.insert(0, str(a.finaliser_dir))
    import finalise_daily_summary as fin

    db = fin.connect_database(a.db)
    db.execute("BEGIN IMMEDIATE")
    n = db.execute(f"SELECT count(*) FROM observation WHERE {BAD}").fetchone()[0]
    print("minutes to clear:", n)
    if n != 5908:
        raise SystemExit(f"expected 5908 bad minutes (5,907 stuck + 1 zero), found {n}; aborting")

    if a.apply:
        a.backup_dir.mkdir(parents=True, exist_ok=True)
        dump(db, f"SELECT * FROM observation WHERE {BAD}", (), a.backup_dir / "observation.csv")
        marks = ",".join("?" for _ in DAYS)
        dump(db, f"SELECT * FROM daily_summary WHERE day IN ({marks})", DAYS, a.backup_dir / "daily_summary.csv")
        dump(db, "SELECT * FROM monthly_summary WHERE month='2022-07'", (), a.backup_dir / "monthly_summary.csv")
        dump(db, "SELECT * FROM annual_summary WHERE year=2022", (), a.backup_dir / "annual_summary.csv")

    db.execute(f"UPDATE observation SET temperature_c=NULL,humidity_percent=NULL,heat_index_c=NULL WHERE {BAD}")

    for day in DAYS:
        expected = db.execute("SELECT expected_observation_count FROM daily_summary WHERE day=?", (day,)).fetchone()[0]
        db.execute(DAILY_SQL, (day, expected, expected, day))

    fin.upsert_monthly_summary(db, fin.build_monthly_summary(db, "2022-07"))

    # Annual temperature/humidity/dew columns, derived from the monthly rows as the original builder did.
    def weighted(col):
        num, den = db.execute(
            f"SELECT SUM({col}*observation_count), SUM(CASE WHEN {col} IS NOT NULL THEN observation_count ELSE 0 END) "
            "FROM monthly_summary WHERE substr(month,1,4)='2022'"
        ).fetchone()
        return num / den if num is not None and den else None

    lo, hi = db.execute(
        "SELECT MIN(temperature_min),MAX(temperature_max) FROM monthly_summary WHERE substr(month,1,4)='2022'"
    ).fetchone()
    db.execute(
        "UPDATE annual_summary SET temperature_min=?,temperature_max=?,temperature_mean=?,humidity_mean=?,dew_point_mean=? WHERE year=2022",
        (lo, hi, weighted("temperature_mean"), weighted("humidity_mean"), weighted("dew_point_mean")),
    )

    for label, sql in (
        ("daily", "SELECT day,temperature_min,temperature_max,temperature_mean,humidity_mean FROM daily_summary WHERE day BETWEEN '2022-07-01' AND '2022-07-06'"),
        ("monthly", "SELECT month,temperature_min,temperature_max,temperature_mean FROM monthly_summary WHERE month='2022-07'"),
        ("annual", "SELECT year,temperature_min,temperature_max,temperature_mean FROM annual_summary WHERE year=2022"),
    ):
        for row in db.execute(sql):
            print(label, tuple(row))
    left = db.execute("SELECT max(temperature_c) FROM observation WHERE timestamp_utc>=1656633600 AND timestamp_utc<1657238400").fetchone()[0]
    print("max temperature that week after repair:", left)

    if a.apply:
        db.commit()
        print("APPLIED. Backups in", a.backup_dir)
    else:
        db.rollback()
        print("Dry run: rolled back. Re-run with --apply.")


if __name__ == "__main__":
    main()
