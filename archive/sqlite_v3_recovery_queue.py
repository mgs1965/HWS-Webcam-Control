#!/usr/bin/env python3
"""HWS Stage 3C read-only recovery queue integration."""

import importlib.util
import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

RECOVERY = Path(
    "recover_live_meteobridge_minutes_v2.py"
).resolve()

# Default historical test window.
DEFAULT_START = "2026-12-04T10:00:00Z"
DEFAULT_END = "2026-12-04T16:00:00Z"

MAX_REQUESTS = 10
MIN_COVERAGE = 0.70

CORE = {
    "th0temp", "th0hum",
    "th1!0temp", "th1!0hum",
    "th2!0temp", "th2!0hum",
    "thb0temp", "thb1!0temp",
    "wind1wind", "wind1avgwind",
    "wind2!0wind", "wind2!0avgwind",
}

def ro(path):
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True
    )

def utc(ts):
    return datetime.fromtimestamp(
        ts, timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")

def supported_sensors():
    spec = importlib.util.spec_from_file_location(
        "hws_recovery", RECOVERY
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return {
        (station, code)
        for source, station, code, scale
        in module.SENSORS
    }

def checkpoint_decision(row, now):
    if row is None:
        return "NEW"

    status, attempts, retry_at, terminal = row

    if status == "COMPLETE":
        return "SKIP_COMPLETE"

    if status == "SOURCE_UNAVAILABLE":
        return "SKIP_SOURCE_UNAVAILABLE"

    if terminal or attempts >= 5:
        return "SKIP_TERMINAL"

    if status == "RUNNING":
        return "SKIP_RUNNING"

    if retry_at:
        due = datetime.fromisoformat(retry_at)

        if due.tzinfo is None:
            return "SKIP_INVALID_RETRY"

        if now < due:
            return "WAIT"

    return "READY"

def parse_utc(value):
    dt = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if dt.tzinfo is None:
        raise ValueError("Timezone required")

    return int(dt.timestamp())


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--weather-db", type=Path)
    parser.add_argument("--checkpoints-db", type=Path)
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable recovery queue"
    )

    args = parser.parse_args()

    global WEATHER, CHECKPOINTS

    if args.weather_db is not None:
        WEATHER = args.weather_db.resolve()

    if args.checkpoints_db is not None:
        CHECKPOINTS = args.checkpoints_db.resolve()

    production = Path(
        "/mnt/weathercam/data/harpenden_weather.db"
    ).resolve()

    if WEATHER.resolve() == production:
        parser.error("Production weather database prohibited")

    if CHECKPOINTS.resolve() == production:
        parser.error("Production checkpoint database prohibited")

    try:
        start = parse_utc(args.start)
        end = parse_utc(args.end)
    except ValueError as exc:
        parser.error(str(exc))

    if start >= end:
        parser.error("Start must precede end")

    if end - start > 6 * 3600:
        parser.error("Maximum window is six hours")

    if start % 60 or end % 60:
        parser.error("Window must be minute-aligned")

    now = int(datetime.now(timezone.utc).timestamp())

    if end > now:
        parser.error("Future recovery prohibited")

    if start < now - 30 * 86400:
        parser.error("Historical age exceeds 30 days")
    assert WEATHER.is_file()
    assert CHECKPOINTS.is_file()
    assert RECOVERY.is_file()

    supported = supported_sensors()
    expected = set(range(start, end, 60))
    now = datetime.now(timezone.utc)

    with ro(WEATHER) as weather, ro(CHECKPOINTS) as cp:

        sensors = weather.execute("""
            SELECT s.id,s.station_id,s.code
            FROM sensor s
            JOIN weather_station w
              ON w.id=s.station_id
            WHERE s.is_active=1
              AND w.active=1
            ORDER BY s.station_id,s.id
        """).fetchall()

        observed = defaultdict(set)

        for sid, ts in weather.execute("""
            SELECT sensor_id,timestamp_utc
            FROM sensor_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
        """, (start, end)):
            if ts % 60 == 0:
                observed[sid].add(ts)

        candidates = []

        for sid, station, code in sensors:
            if (station, code) not in supported:
                continue

            actual = observed[sid]

            if len(actual) / len(expected) < MIN_COVERAGE:
                continue

            first = min(actual)
            last = max(actual)

            missing = sorted(
                ts for ts in expected
                if first <= ts <= last
                and ts not in actual
            )

            hours = defaultdict(set)

            for ts in missing:
                hours[(ts // 3600) * 3600].add(ts)

            for hour, minutes in hours.items():
                checkpoint = cp.execute("""
                    SELECT status,attempt_count,
                           next_retry_at,terminal_failure,
                           remaining_missing
                    FROM recovery_checkpoint
                    WHERE station_id=?
                      AND sensor_code=?
                      AND hour_utc=?
                """, (station, code, hour)).fetchone()

                decision = checkpoint_decision(
                    checkpoint[:4] if checkpoint else None,
                    now
                )

                recorded_remaining = (
                    checkpoint[4]
                    if checkpoint else None
                )

                full_hour_observed = {
                    ts for (ts,) in weather.execute(
                        '''
                        SELECT timestamp_utc
                        FROM sensor_observation
                        WHERE sensor_id=?
                          AND timestamp_utc>=?
                          AND timestamp_utc<?
                          AND source_resolution_minutes=1
                        ''',
                        (sid, hour, hour + 3600)
                    )
                    if ts % 60 == 0
                }

                required = set(
                    range(hour, hour + 3600, 60)
                )

                actual_remaining = len(
                    required - full_hour_observed
                )

                inconsistent = (
                    recorded_remaining is not None
                    and recorded_remaining != actual_remaining
                )

                # Preserve completed and terminal states.
                # Other inconsistent checkpoints require review.
                if inconsistent and decision in (
                    "READY", "WAIT"
                ):
                    decision = "REVIEW"

                # Never schedule recovery when all
                # observations already exist.
                if actual_remaining == 0 and decision in (
                    "NEW", "READY", "REVIEW"
                ):
                    decision = "VERIFY"

                candidates.append({
                    "station": station,
                    "sensor": code,
                    "hour": hour,
                    "missing": len(minutes),
                    "recorded_remaining": recorded_remaining,
                    "actual_remaining": actual_remaining,
                    "inconsistent": inconsistent,
                    "decision": decision,
                    "core": code in CORE,
                })

        candidates.sort(
            key=lambda r: (
                0 if r["core"] else 1,
                -r["missing"],
                r["hour"],
                r["station"],
                r["sensor"],
            )
        )

        permitted = [
            r for r in candidates
            if r["decision"] in ("NEW", "READY")
        ]

        selected = permitted[:MAX_REQUESTS]

        # Group selected requests by historical hour.
        grouped = defaultdict(list)

        for item in selected:
            grouped[item["hour"]].append(item)

        if args.json:
            payload = {
                "mode": "READ_ONLY",
                "window_start": start,
                "window_end": end,
                "request_limit": MAX_REQUESTS,
                "candidate_count": len(candidates),
                "permitted_count": len(permitted),
                "selected_count": len(selected),
                "deferred_count": max(
                    0, len(permitted) - len(selected)
                ),
                "selected": selected,
                "grouped_hours": [
                    {
                        "hour": hour,
                        "stations": sorted({
                            item["station"]
                            for item in items
                        }),
                        "request_count": len(items),
                        "requests": items,
                    }
                    for hour, items in sorted(
                        grouped.items()
                    )
                ],
            }

            print(json.dumps(
                payload,
                indent=2,
                sort_keys=True
            ))
            return

        print("===== STAGE 4 SHARED-HOUR GROUPING =====")
        print("Mode: READ ONLY")
        print()

        for hour in sorted(grouped):
            items = grouped[hour]

            stations = sorted({
                item["station"]
                for item in items
            })

            print(
                f"Hour: {utc(hour)} "
                f"requests={len(items)} "
                f"stations={stations}"
            )

            for item in items:
                print(
                    f"  station={item['station']} "
                    f"sensor={item['sensor']} "
                    f"missing={item['missing']} "
                    f"decision={item['decision']}"
                )

        print()
        print("Grouped hours:", len(grouped))
        print(
            "Scheduled requests:",
            sum(len(items) for items in grouped.values())
        )
        print()

        print("===== STAGE 3C RECOVERY QUEUE =====")
        print("Mode: READ ONLY")
        print("Window:", utc(start), "to", utc(end))
        print()

        print("===== SELECTED REQUESTS =====")

        for index, item in enumerate(selected, 1):
            print(
                f"{index:2}. "
                f"{item['decision']:5} "
                f"station={item['station']} "
                f"sensor={item['sensor']} "
                f"hour={utc(item['hour'])} "
                f"missing={item['missing']}"
            )

        counts = defaultdict(int)

        for item in candidates:
            counts[item["decision"]] += 1

        print()
        print("===== SUMMARY =====")
        print("Candidate requests:", len(candidates))

        mismatches = [
            r for r in candidates
            if r["inconsistent"]
        ]

        print(
            "Checkpoint count mismatches:",
            len(mismatches)
        )

        for item in mismatches:
            print(
                "REVIEW:",
                f"station={item['station']}",
                f"sensor={item['sensor']}",
                f"hour={utc(item['hour'])}",
                f"recorded={item['recorded_remaining']}",
                f"actual={item['actual_remaining']}",
                f"decision={item['decision']}"
            )

        for decision in sorted(counts):
            print(decision + ":", counts[decision])

        print("Permitted requests:", len(permitted))
        print("Selected requests:", len(selected))
        print(
            "Deferred permitted requests:",
            max(0, len(permitted) - len(selected))
        )

        print()
        print("No checkpoint changes")
        print("No weather database changes")
        print("No Meteobridge requests")
        print("STAGE 3C QUEUE INTEGRATION COMPLETE")

if __name__ == "__main__":
    main()
