#!/usr/bin/env python3
"""HWS Stage 3C guarded clone-only recovery controller."""

import argparse
import importlib.util
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from sqlite_v3_recovery_transitions import decide
from sqlite_v3_recovery_atomic_start import start_atomic
from sqlite_v3_recovery_finalise import finalise_atomic
from sqlite_v3_recovery_resume import verify as verify_resume
from sqlite_v3_recovery_resume import main as resume_main
from sqlite_v3_recovery_interrupted import reconcile as reconcile_interrupted

ROOT = Path("/mnt/weathercam/HWS-Webcam-Control")
BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"
CHECKPOINTS = BASE / "outage-recovery-checkpoints-test.db"

RECOVERY = ROOT / "recover_live_meteobridge_minutes_v2.py"
RETRY = ROOT / "sqlite_v3_recovery_retry.py"

ENV_FILE = Path("/etc/weathercam/dashboard.env")

PRODUCTION = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)



def load_module(path, name):
    spec = importlib.util.spec_from_file_location(
        name, path
    )

    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def readonly(path):
    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True
    )


def count_missing(db, sensor_id, hour):
    observed = {
        ts for (ts,) in db.execute(
            """
            SELECT timestamp_utc
            FROM sensor_observation
            WHERE sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<?
              AND source_resolution_minutes=1
            """,
            (sensor_id, hour, hour + 3600)
        )
        if ts % 60 == 0
    }

    required = set(range(hour, hour + 3600, 60))

    return len(required - observed)


def credentials_environment():
    """Use credentials supplied by the service environment."""

    required = (
        "HWS_METEOBRIDGE_URL",
        "HWS_METEOBRIDGE_PASSWORD",
    )

    missing = [
        key for key in required
        if not os.environ.get(key)
    ]

    if missing:
        raise RuntimeError(
            "Meteobridge service environment incomplete"
        )

    # Username is optional in the recovery script.
    return os.environ.copy()


def preflight(checkpoint_id):
    for path in (WEATHER, CHECKPOINTS, RECOVERY, RETRY):
        if not path.is_file():
            raise RuntimeError(f"Missing: {path}")

    if WEATHER.resolve() == PRODUCTION.resolve():
        raise RuntimeError("Production weather DB prohibited")

    if CHECKPOINTS.resolve() == PRODUCTION.resolve():
        raise RuntimeError("Production checkpoint DB prohibited")

    recovery = load_module(
        RECOVERY, "hws_recovery_guarded"
    )

    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as db:
        row = cp.execute(
            """
            SELECT station_id,sensor_code,hour_utc,
                   remaining_missing,attempt_count,
                   status,next_retry_at,terminal_failure
            FROM recovery_checkpoint
            WHERE id=?
            """,
            (checkpoint_id,)
        ).fetchone()

        if row is None:
            raise RuntimeError("Checkpoint missing")

        (
            station, code, hour, remaining,
            attempts, status, retry_at, terminal
        ) = row

        if status not in ("PENDING", "PARTIAL", "FAILED"):
            raise RuntimeError(
                f"Checkpoint not executable: {status}"
            )

        if terminal or attempts >= 5:
            raise RuntimeError("Retry limit reached")

        if retry_at:
            due = datetime.fromisoformat(retry_at)

            if due.tzinfo is None:
                raise RuntimeError("Invalid retry timezone")

            if datetime.now(timezone.utc) < due:
                raise RuntimeError("Retry not due")

        supported = {
            (st, destination)
            for source, st, destination, scale
            in recovery.SENSORS
        }

        if (station, code) not in supported:
            raise RuntimeError("Unsupported sensor")

        sensor = db.execute(
            """
            SELECT id FROM sensor
            WHERE station_id=?
              AND code=?
              AND is_active=1
            """,
            (station, code)
        ).fetchone()

        if sensor is None:
            raise RuntimeError("Sensor mapping missing")

        now = int(datetime.now(timezone.utc).timestamp())

        if hour < 0 or hour % 3600:
            raise RuntimeError("Invalid recovery hour")

        if hour < now - recovery.MAX_HISTORY_SECONDS:
            raise RuntimeError("Historical limit exceeded")

        if hour + 3540 > now:
            raise RuntimeError("Future recovery prohibited")

        if 3540 > recovery.MAX_WINDOW_SECONDS:
            raise RuntimeError("Recovery window too large")

        actual = count_missing(db, sensor[0], hour)

        if actual != remaining or actual == 0:
            raise RuntimeError(
                "Checkpoint requires reconciliation"
            )

        return station, code, hour, sensor[0], actual


def run_recovery(code, hour):
    env = credentials_environment()

    command = [
        sys.executable,
        str(RECOVERY),
        "--db", str(WEATHER),
        "--start", str(hour),
        "--end", str(hour + 3540),
        "--only", code,
        "--commit",
        "--delay", "2",
    ]

    result = subprocess.run(
        command,
        env=env,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    # Do not print URLs, credentials or raw exception details.
    print("Recovery exit code:", result.returncode)

    if result.returncode != 0:
        raise RuntimeError(
            f"Recovery subprocess exited {result.returncode}"
        )



def latest_batch_id():
    """Return the latest audit ID before recovery."""
    with readonly(WEATHER) as db:
        return db.execute(
            "SELECT COALESCE(MAX(id),0) FROM import_batch"
        ).fetchone()[0]


def verify_recovery_batch(previous_id, hour, before, after):
    """Verify the new recovery audit against SQLite observations."""

    with readonly(WEATHER) as db:
        rows = db.execute(
            """
            SELECT
                b.id,
                s.code,
                b.source_path,
                b.selection_start,
                b.selection_end,
                b.status,
                b.rows_read,
                b.rows_inserted,
                b.rows_rejected
            FROM import_batch b
            JOIN source_system s
              ON s.id=b.source_system_id
            WHERE b.id>?
            ORDER BY b.id
            """,
            (previous_id,)
        ).fetchall()

    if len(rows) != 1:
        raise RuntimeError(
            "Expected exactly one new recovery audit batch"
        )

    (
        batch_id,
        source,
        source_path,
        selection_start,
        selection_end,
        status,
        rows_read,
        rows_inserted,
        rows_rejected
    ) = rows[0]

    start_iso = datetime.fromtimestamp(
        hour, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    end_iso = datetime.fromtimestamp(
        hour + 3540, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    if source != "METEOBRIDGE_LIVE_RECOVERY":
        raise RuntimeError("Unexpected recovery source")

    if source_path != "meteobridge:database-ui:minute":
        raise RuntimeError("Unexpected recovery source path")

    if selection_start != start_iso or selection_end != end_iso:
        raise RuntimeError("Recovery audit window mismatch")

    if status.lower() != "completed":
        raise RuntimeError("Recovery batch not completed")

    if rows_read is None or rows_read < 0:
        raise RuntimeError("Invalid recovery rows_read")

    if rows_inserted is None or rows_inserted != before - after:
        raise RuntimeError("Recovery insertion count mismatch")

    if rows_rejected is None or rows_rejected < 0:
        raise RuntimeError("Invalid recovery rejection count")

    print("Verified recovery batch:", batch_id)
    print("Audit rows read:", rows_read)
    print("Audit rows inserted:", rows_inserted)
    print("Audit rows rejected:", rows_rejected)

    return batch_id

def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True
    )

    parser.add_argument(
        "--execute",
        action="store_true"
    )

    parser.add_argument(
        "--reconcile",
        action="store_true"
    )

    parser.add_argument(
        "--resume",
        action="store_true"
    )

    parser.add_argument(
        "--batch-id",
        type=int
    )

    parser.add_argument(
        "--resume-commit",
        action="store_true"
    )

    args = parser.parse_args()

    if args.checkpoint <= 0:
        parser.error("Checkpoint ID must be positive")

    if sum((
        args.reconcile,
        args.resume,
        args.execute
    )) > 1:
        parser.error(
            "--reconcile, --resume and --execute "
            "are mutually exclusive"
        )

    if args.batch_id is not None and not args.resume:
        parser.error("--batch-id requires --resume")

    if args.resume_commit and not args.resume:
        parser.error("--resume-commit requires --resume")

    if args.resume:
        if args.batch_id is None or args.batch_id <= 0:
            parser.error(
                "--resume requires a positive --batch-id"
            )

        print("===== GUARDED RECOVERY RESUME =====")
        print("Mode: READ ONLY")
        print("Checkpoint:", args.checkpoint)
        print("Batch:", args.batch_id)

        attempt_id, before, after, decision = verify_resume(
            args.checkpoint,
            args.batch_id
        )

        print("Attempt:", attempt_id)
        print("Missing before:", before)
        print("Missing after:", after)
        print("Proposed status:", decision.status)
        print("Verified insertions:", decision.inserted)
        print()
        print("PASS: Resume evidence verified")

        if args.resume_commit:
            with sqlite3.connect(str(CHECKPOINTS)) as cp:
                cp.execute("PRAGMA foreign_keys=ON")
                cp.execute("BEGIN IMMEDIATE")

                try:
                    # Reverify immediately before committing.
                    check_id, check_before, check_after, check_decision = (
                        verify_resume(
                            args.checkpoint,
                            args.batch_id
                        )
                    )

                    if (
                        check_id != attempt_id
                        or check_before != before
                        or check_after != after
                        or check_decision.status != decision.status
                        or check_decision.remaining != decision.remaining
                        or check_decision.inserted != decision.inserted
                        or check_decision.terminal != decision.terminal
                    ):
                        raise RuntimeError(
                            "Recovery evidence changed"
                        )

                    finalise_atomic(
                        cp,
                        checkpoint_id=args.checkpoint,
                        attempt_id=attempt_id,
                        batch_id=args.batch_id,
                        before=before,
                        after=after,
                        audit_inserted=decision.inserted,
                    )

                    cp.commit()

                except BaseException:
                    cp.rollback()
                    raise

            print("PASS: Verified resume finalised")
        else:
            print("No database changes made")

        print("No Meteobridge requests")
        return

    if args.reconcile:
        print("===== GUARDED INTERRUPTION RECONCILIATION =====")
        print("Mode: READ ONLY")
        print("Checkpoint:", args.checkpoint)

        decision, reason = reconcile_interrupted(
            args.checkpoint
        )

        print("Decision:", decision)
        print("Reason:", reason)
        print("No recovery executed")
        print("No database changes made")

        return

    station, code, hour, sensor_id, before = preflight(args.checkpoint)

    print("===== GUARDED RECOVERY CONTROLLER =====")
    print("Checkpoint:", args.checkpoint)
    print("Station:", station)
    print("Sensor:", code)
    print("Missing before:", before)
    print("Target:", WEATHER)

    if not args.execute:
        print("Mode: DRY RUN")
        print("PASS: Guarded execution preflight")
        return

    print("Mode: CLONE-ONLY EXECUTION", flush=True)

    retry = load_module(RETRY, "hws_retry_guarded")

    # Capture the recovery batch boundary before execution.
    previous_batch = latest_batch_id()

    # Atomically start the checkpoint and persist its attempt.
    with retry.connect() as cp:
        cp.execute("PRAGMA foreign_keys=ON")
        cp.execute("BEGIN IMMEDIATE")

        try:
            attempt_id, attempt_number = start_atomic(
                cp,
                checkpoint_id=args.checkpoint,
                starting_batch_id=previous_batch,
            )

            cp.commit()

        except BaseException:
            cp.rollback()
            raise

    print("Recovery attempt ID:", attempt_id)
    print("Attempt number:", attempt_number)
    print("Starting batch ID:", previous_batch)

    try:

        run_recovery(code, hour)

        with readonly(WEATHER) as weather:
            after = count_missing(
                weather, sensor_id, hour
            )

        if after > before:
            raise RuntimeError(
                "Missing observations increased"
            )

        inserted = before - after

        batch_id = verify_recovery_batch(
            previous_batch,
            hour,
            before,
            after
        )

        # Finalise attempt and checkpoint together.
        with sqlite3.connect(str(CHECKPOINTS)) as cp:
            cp.execute("PRAGMA foreign_keys=ON")
            cp.execute("BEGIN IMMEDIATE")

            try:
                decision = finalise_atomic(
                    cp,
                    checkpoint_id=args.checkpoint,
                    attempt_id=attempt_id,
                    batch_id=batch_id,
                    before=before,
                    after=after,
                    audit_inserted=inserted,
                )

                cp.commit()

            except BaseException:
                cp.rollback()
                raise

        status = decision.status

        print("Missing after:", after)
        print("Recovered observations:", inserted)
        print("Checkpoint status:", status)

    except BaseException:
        # Recovery may already have committed to the weather
        # clone. Preserve RUNNING/STARTED for reconciliation.
        print(
            "HOLD: Recovery outcome uncertain. "
            "Reconcile the attempt before retrying.",
            file=sys.stderr,
        )
        raise

    print("GUARDED RECOVERY EXECUTION COMPLETE")


if __name__ == "__main__":
    main()
