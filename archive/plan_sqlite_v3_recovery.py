#!/usr/bin/env python3
"""HWS SQLite v3 recovery planner. Read-only, no network."""

import argparse
import importlib.util
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from sqlite_v3_collector_health import classify

DEFAULT_DB = (
    "/mnt/weathercam/meteobridge-analysis/"
    "outage-recovery-v2-test-20261205.db"
)

RECOVERY_SCRIPT = Path(__file__).resolve().with_name(
    "recover_live_meteobridge_minutes_v2.py"
)

ANCHORS = {
    0: "th0temp",
    1: "th1!0temp",
    2: "th2!0temp",
}


def utc(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")


def load_supported():
    spec = importlib.util.spec_from_file_location(
        "hws_recovery_v2", RECOVERY_SCRIPT
    )
    if spec is None or spec.loader is None:
        raise SystemExit("Recovery module unavailable")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return {
        (station, code)
        for source, station, code, scale
        in module.SENSORS
    }


def main():
    p = argparse.ArgumentParser()

    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--hours", type=int, default=6)
    p.add_argument(
        "--clone-rehearsal",
        action="store_true",
        help="Evaluate frozen clone health at --as-of time"
    )
    p.add_argument(
        "--as-of",
        help="Analysis time in UTC, e.g. 2026-12-05T17:02:00Z"
    )
    p.add_argument("--grace-minutes", type=int, default=10)
    p.add_argument("--min-coverage", type=float, default=0.70)
    p.add_argument("--max-requests", type=int, default=10)
    p.add_argument("--delay", type=float, default=2.0)
    p.add_argument("--max-report", type=int, default=10)

    a = p.parse_args()

    if not 1 <= a.hours <= 6:
        p.error("--hours must be 1 through 6")

    if not 0 <= a.grace_minutes <= 60:
        p.error("--grace-minutes must be 0 through 60")

    if not 0 < a.min_coverage <= 1:
        p.error("--min-coverage must be (0,1]")

    if not 1 <= a.max_requests <= 10:
        p.error("--max-requests must be 1 through 10")

    if a.delay < 2:
        p.error("--delay must be at least 2 seconds")

    if not 1 <= a.max_report <= 100:
        p.error("--max-report must be 1 through 100")

    path = Path(a.db).resolve()

    if not path.is_file():
        raise SystemExit("Database missing")

    if a.clone_rehearsal:
        if not a.as_of:
            p.error("--clone-rehearsal requires --as-of")

        allowed = Path(
            "/mnt/weathercam/meteobridge-analysis"
        ).resolve()

        if allowed not in path.parents:
            p.error(
                "Clone rehearsal requires analysis directory"
            )

        production = Path(
            "/mnt/weathercam/data/harpenden_weather.db"
        ).resolve()

        if path == production:
            p.error("Production database prohibited")

    supported = load_supported()

    real_now = int(datetime.now(timezone.utc).timestamp())

    if a.as_of:
        try:
            analysis_time = datetime.fromisoformat(
                a.as_of.replace("Z", "+00:00")
            )
            if analysis_time.tzinfo is None:
                raise ValueError("Timezone required")
            now = int(analysis_time.timestamp())
        except ValueError as exc:
            p.error(f"Invalid --as-of timestamp: {exc}")
    else:
        now = real_now

    if now > real_now:
        p.error("--as-of cannot be in the future")

    if now < real_now - 30 * 86400:
        p.error("--as-of exceeds historical safety limit")

    end = (
        now // 60
    ) * 60 - a.grace_minutes * 60

    start = end - a.hours * 3600

    if start < now - 30 * 86400:
        raise SystemExit("Outside historical recovery horizon")

    expected = set(range(start, end, 60))

    db = sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True
    )

    try:
        latest = db.execute(
            """
            SELECT MAX(timestamp_utc)
            FROM sensor_observation
            WHERE source_resolution_minutes=1
            """
        ).fetchone()[0]

        if latest is None:
            raise SystemExit("No minute observations")

        # Collector health is assessed against actual current
        # UTC time, not the historical analysis --as-of time.
        health_now = (
            now if a.clone_rehearsal else real_now
        )

        health = classify(latest, health_now)

        print("===== COLLECTOR HEALTH GATE =====")
        print("Status:", health)

        if health != "HEALTHY":
            print(
                "HOLD: Automatic recovery planning blocked"
            )
            print("No recovery requests scheduled")
            print("No database changes")
            return

        latest_complete = (latest // 60) * 60

        sensors = db.execute(
            """
            SELECT s.id,s.station_id,s.code
            FROM sensor s
            JOIN weather_station w
              ON w.id=s.station_id
            WHERE s.is_active=1
              AND w.active=1
            ORDER BY s.station_id,s.id
            """
        ).fetchall()

        # Station health uses each station's anchor sensor.
        station_health = {}

        for station, code in ANCHORS.items():
            row = db.execute(
                """
                SELECT MAX(o.timestamp_utc)
                FROM sensor_observation o
                JOIN sensor s ON s.id=o.sensor_id
                WHERE s.station_id=?
                  AND s.code=?
                  AND o.source_resolution_minutes=1
                """,
                (station, code)
            ).fetchone()

            station_health[station] = classify(
                row[0], health_now
            )

        print("Station health:", station_health)

        observed = defaultdict(set)

        for sid, ts in db.execute(
            """
            SELECT sensor_id,timestamp_utc
            FROM sensor_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
            """,
            (start, end)
        ):
            if ts % 60 == 0:
                observed[sid].add(ts)

        anchor_ids = {
            station: sid
            for sid, station, code in sensors
            if ANCHORS.get(station) == code
        }

        if set(anchor_ids) != set(ANCHORS):
            raise SystemExit("Missing reference station sensors")

        anchor_missing = {
            station: expected - observed[sid]
            for station, sid in anchor_ids.items()
        }

        shared = {
            ts
            for ts in set.intersection(
                *anchor_missing.values()
            )
            if ts <= latest_complete
        }

        trailing_unverified = {
            ts for ts in expected
            if ts > latest_complete
        }

        # One candidate per destination sensor and hour.
        candidates = {}

        unavailable = 0
        unsupported = 0
        eligible = 0
        missing_total = 0

        for sid, station, code in sensors:
            if station_health.get(station) != "HEALTHY":
                unavailable += 1
                continue

            actual = observed[sid]

            coverage = len(actual) / len(expected)

            if coverage < a.min_coverage:
                unavailable += 1
                continue

            if (station, code) not in supported:
                unsupported += 1
                continue

            if not actual:
                unavailable += 1
                continue

            eligible += 1

            # Do not infer gaps outside observed activity.
            first = min(actual)
            last = max(actual)

            missing = sorted(
                ts for ts in expected
                if first <= ts <= last
                and ts <= latest_complete
                and ts not in actual
            )

            missing_total += len(missing)

            for ts in missing:
                hour = (ts // 3600) * 3600
                key = (station, code, hour)

                if key not in candidates:
                    candidates[key] = {
                        "station": station,
                        "sensor": code,
                        "hour": hour,
                        "minutes": set(),
                        "outage": set(),
                    }

                candidates[key]["minutes"].add(ts)

                if ts in shared:
                    candidates[key]["outage"].add(ts)

        CORE_CODES = {
            "th0temp", "th0hum",
            "th1!0temp", "th1!0hum",
            "th2!0temp", "th2!0hum",
            "thb0temp", "thb1!0temp",
            "wind1wind", "wind1avgwind",
            "wind2!0wind", "wind2!0avgwind",
        }

        queue = list(candidates.values())

        # Priority:
        # 1. Shared collector outage.
        # 2. Most missing minutes within a sensor-hour.
        # 3. Oldest hour first.
        queue.sort(
            key=lambda r: (
                0 if r["outage"] else 1,
                0 if r["sensor"] in CORE_CODES else 1,
                -len(r["minutes"]),
                r["hour"],
                r["station"],
                r["sensor"],
            )
        )

        selected = queue[:a.max_requests]
        deferred = queue[a.max_requests:]

        print("===== HWS RECOVERY PLANNER STAGE 2C =====")
        print("Mode: READ ONLY / NO NETWORK")
        print("Database:", path)
        print("Start:", utc(start))
        print("End:", utc(end))
        print("Grace minutes:", a.grace_minutes)
        print()

        print("===== REFERENCE STATIONS =====")

        for station in sorted(anchor_missing):
            print(
                f"Station {station}: "
                f"{len(anchor_missing[station])} missing"
            )

        print("Shared outage minutes:", len(shared))
        print(
            "Unverified trailing minutes:",
            len(trailing_unverified)
        )

        print()
        print("===== PRIORITISED REQUEST QUEUE =====")

        for index, item in enumerate(selected, 1):
            category = (
                "COLLECTOR_OUTAGE"
                if item["outage"]
                else "SENSOR_GAP"
            )

            print(
                f"{index:2}. {category} "
                f"station={item['station']} "
                f"sensor={item['sensor']} "
                f"hour={utc(item['hour'])} "
                f"missing={len(item['minutes'])}"
            )

        print()
        print("===== SUMMARY =====")

        print("Active sensors:", len(sensors))
        print("Eligible sensors:", eligible)
        print("Unavailable sensors:", unavailable)
        print("Unsupported sensors:", unsupported)
        print("Missing sensor-minutes:", missing_total)

        print("Total candidate requests:", len(queue))
        print("Selected requests:", len(selected))
        print("Deferred requests:", len(deferred))

        print(
            "Selected missing sensor-minutes:",
            sum(len(x["minutes"]) for x in selected)
        )

        print("Planned request delay:", a.delay, "seconds")

        print()
        print("No Meteobridge requests executed")
        print("No database changes made")
        print("READ-ONLY RECOVERY PLANNING COMPLETE")

    finally:
        db.close()


if __name__ == "__main__":
    main()
