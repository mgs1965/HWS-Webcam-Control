#!/usr/bin/env python3
"""Read-only HWS production rollback readiness checker.

Checks candidate weather and checkpoint databases.
Never restores, modifies or executes recovery.
"""

import argparse
from contextlib import closing
from dataclasses import dataclass
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


def readonly(path):
    path = Path(path).resolve(strict=True)

    if not path.is_file():
        raise RuntimeError("Database path is not a file")

    return sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
    )


def check_database(db, name):
    result = db.execute(
        "PRAGMA integrity_check"
    ).fetchone()[0]

    if result != "ok":
        raise RuntimeError(
            f"{name} SQLite integrity failure"
        )

    violations = db.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if violations:
        raise RuntimeError(
            f"{name} foreign-key violations"
        )


@dataclass(frozen=True)
class _RecordedWorker:
    starting_batch: int
    binding: dict

    def as_dict(self):
        return self.binding


def verify_reconciled_no_batch(weather, cp, checkpoint_id, attempt_id):
    """Check durable consistency, not live stop proof or restore permission."""
    from sqlite_v3_recovery_stage8_authorisation import (
        canonical_digest, canonical_uuid, digest_value, strict_json,
    )
    from sqlite_v3_recovery_stage8_config import (
        APPROVED_HOUR, APPROVED_SENSOR, WorkerRun,
    )
    from sqlite_v3_recovery_stage8_verification import reconciliation_evidence_digest

    required = {
        "recovery_checkpoint": {
            "id", "station_id", "sensor_code", "hour_utc", "status",
            "remaining_missing", "attempt_count", "terminal_failure",
            "next_retry_at", "inserted_total", "last_error", "updated_at",
        },
        "recovery_attempt": {
            "id", "checkpoint_id", "attempt_number", "starting_batch_id",
            "recovery_batch_id", "verified_inserted", "remaining_missing",
            "status", "last_error", "completed_at",
        },
        "stage8_execution_claim": {
            "authorisation_id", "attempt_id", "rehearsal_base", "state", "starting_batch_id",
        },
        "stage8_worker_run": {
            "execution_id", "attempt_id", "version", "run_id", "binding",
            "binding_digest", "launch_state", "outcome",
        },
        "stage8_reconciliation_operation": {
            "operation_id", "version", "execution_id", "run_id", "grant_digest",
            "evidence_digest", "action", "outcome", "invocation_id", "supersedes", "applied_at",
        },
        "recovery_attempt_missing_snapshot": {
            "attempt_id", "sensor_id", "timestamp_utc", "starting_collector_batch_id",
        },
    }
    for table, columns in required.items():
        present = {row[1] for row in cp.execute(f"PRAGMA table_info({table})")}
        if not columns <= present:
            raise ValueError(f"Incomplete Stage 8 provenance schema: {table}")
    if (checkpoint_id, attempt_id) != (1, 1):
        raise ValueError("Unsupported Stage 8 checkpoint or attempt")

    claims = cp.execute("""
        SELECT authorisation_id,attempt_id,rehearsal_base,state,starting_batch_id
        FROM stage8_execution_claim
    """).fetchall()
    workers = cp.execute("""
        SELECT execution_id,attempt_id,version,run_id,binding,binding_digest,launch_state,outcome
        FROM stage8_worker_run
    """).fetchall()
    operations = cp.execute("""
        SELECT operation_id,version,execution_id,run_id,grant_digest,evidence_digest,
               action,outcome,invocation_id,supersedes,applied_at
        FROM stage8_reconciliation_operation
    """).fetchall()
    if len(claims) != 1 or len(workers) != 1 or len(operations) != 1:
        raise ValueError("Unique Stage 8 claim, worker and operation required")
    execution_id, claimed_attempt, base, state, starting_batch = claims[0]
    canonical_uuid(execution_id)
    if (
        claimed_attempt != 1 or state != "FAILED"
        or type(starting_batch) is not int or starting_batch <= 0
    ):
        raise ValueError("Closed pinned Stage 8 claim required")

    execution, worker_attempt, version, run_id, content, binding_digest, launch, outcome = workers[0]
    if (execution, worker_attempt, version) != (execution_id, 1, 1) or type(content) is not str:
        raise ValueError("Worker provenance identity mismatch")
    binding = strict_json(content)
    if type(binding) is not dict or set(binding) != set(WorkerRun.__dataclass_fields__):
        raise ValueError("Unsupported worker binding schema")
    for key in ("run_id", "execution_id", "worker_boot_id", "worker_invocation_id"):
        canonical_uuid(binding[key])
    for key in ("code_digest", "engine_digest", "policy_digest"):
        digest_value(binding[key])
    identities = binding["identities"]
    cgroup, cgroup_identity = binding["cgroup"], binding["cgroup_identity"]
    if (
        type(binding["version"]) is not int or binding["version"] != 1
        or type(binding["fixture"]) is not bool
        or (binding["execution_id"], binding["run_id"], binding["base"], binding["starting_batch"])
        != (execution_id, run_id, base, starting_batch)
        or type(binding["starting_batch"]) is not int
        or type(base) is not str or "\x00" in base
        or not Path(base).is_absolute() or str(Path(base)) != base or ".." in Path(base).parts
        or type(identities) is not list or len(identities) != 3
        or any(type(pair) is not list or len(pair) != 2 for pair in identities)
        or any(type(n) is not int or n <= 0 for pair in identities for n in pair)
        or identities[1] == identities[2]
        or type(cgroup_identity) is not list or len(cgroup_identity) != 2
        or any(type(n) is not int or n <= 0 for n in cgroup_identity)
        or type(cgroup) is not str or "\x00" in cgroup
        or not Path(cgroup).is_absolute() or str(Path(cgroup)) != cgroup
        or ".." in Path(cgroup).parts or Path(cgroup).name != binding["worker_unit"]
        or type(binding["bus_id"]) is not str
        or re.fullmatch("[0-9a-f]{32}", binding["bus_id"]) is None
        or type(binding["manager_owner"]) is not str
        or re.fullmatch(r":[0-9]+\.[0-9]+", binding["manager_owner"]) is None
        or binding_digest != canonical_digest(binding)
        or launch not in ("REGISTERED", "LAUNCH_INTENT")
        or outcome not in ("UNKNOWN", "SUCCESS", "FAILED")
        or (launch == "REGISTERED" and outcome != "UNKNOWN")
        or binding["worker_unit"] != f"hws-stage8-davis-clone@{execution_id}.service"
    ):
        raise ValueError("Worker binding changed or unsupported")

    (
        operation_id, version, execution, run, grant_digest, evidence_digest,
        action, result, invocation, supersedes, applied_at,
    ) = operations[0]
    canonical_uuid(operation_id)
    canonical_uuid(invocation)
    digest_value(grant_digest)
    digest_value(evidence_digest)
    if supersedes is not None:
        canonical_uuid(supersedes)
    if (
        version != 1 or (execution, run, result) != (execution_id, run_id, "FAILED")
        or operation_id in (execution_id, run_id) or supersedes == operation_id
        or invocation == binding["worker_invocation_id"]
        or action not in ("FAILED", "ABORT_NO_BATCH")
        or (action == "FAILED" and outcome != "FAILED")
        or type(applied_at) is not str
    ):
        raise ValueError("Unsupported reconciliation operation")
    if datetime.fromisoformat(applied_at).strftime("%Y-%m-%d %H:%M:%S") != applied_at:
        raise ValueError("Invalid reconciliation application time")
    reason = (
        "Stage 8 reconciled aborted with no committed batch"
        if action == "ABORT_NO_BATCH"
        else "Stage 8 reconciled failed worker with no committed batch"
    ) + f"; operation={operation_id}"
    attempt = cp.execute("""
        SELECT checkpoint_id,attempt_number,starting_batch_id,recovery_batch_id,
               verified_inserted,remaining_missing,status,last_error,completed_at
        FROM recovery_attempt WHERE id=?
    """, (attempt_id,)).fetchone()
    if (
        attempt is None or attempt[:4] != (1, 1, starting_batch, None)
        or attempt[4] not in (None, 0) or attempt[5:8] != (None, "FAILED", reason)
        or type(attempt[8]) is not str
    ):
        raise ValueError("No-batch attempt accounting or provenance mismatch")
    completed = datetime.fromisoformat(attempt[8])
    if completed.tzinfo is None or completed.utcoffset() != timedelta(0):
        raise ValueError("UTC no-batch completion time required")
    checkpoint = cp.execute("""
        SELECT station_id,sensor_code,hour_utc,status,remaining_missing,
               attempt_count,terminal_failure,next_retry_at,inserted_total,last_error,updated_at
        FROM recovery_checkpoint WHERE id=?
    """, (checkpoint_id,)).fetchone()
    if checkpoint != (
        0, APPROVED_SENSOR, APPROVED_HOUR, "FAILED",
        1, 1, 0, None, 0, reason, attempt[8],
    ):
        raise ValueError("No-batch checkpoint accounting or provenance mismatch")
    if cp.execute(
        "SELECT COUNT(*) FROM recovery_attempt WHERE checkpoint_id=?", (checkpoint_id,),
    ).fetchone() != (1,):
        raise ValueError("Unsupported additional checkpoint attempt")
    if weather.execute("SELECT MAX(id) FROM import_batch").fetchone() != (starting_batch,):
        raise ValueError("No-batch boundary history changed")
    sensors = weather.execute(
        "SELECT id FROM sensor WHERE station_id=0 AND code=?", (APPROVED_SENSOR,),
    ).fetchall()
    if len(sensors) != 1:
        raise ValueError("No-batch sensor identity mismatch")
    sensor_id = sensors[0][0]
    missing = APPROVED_HOUR + 24 * 60
    observations = weather.execute("""
        SELECT timestamp_utc FROM sensor_observation
        WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?
          AND source_resolution_minutes=1
    """, (sensor_id, APPROVED_HOUR, APPROVED_HOUR + 3600)).fetchall()
    expected = set(range(APPROVED_HOUR, APPROVED_HOUR + 3600, 60)) - {missing}
    if (
        len(observations) != 59 or any(type(ts) is not int for (ts,) in observations)
        or {ts for (ts,) in observations} != expected
    ):
        raise ValueError("No-batch missing-observation evidence changed")
    snapshot = cp.execute("""
        SELECT sensor_id,timestamp_utc,starting_collector_batch_id
        FROM recovery_attempt_missing_snapshot WHERE attempt_id=?
    """, (attempt_id,)).fetchall()
    if (
        len(snapshot) != 1 or snapshot[0][:2] != (sensor_id, missing)
        or type(snapshot[0][2]) is not int or not 0 <= snapshot[0][2] <= starting_batch
    ):
        raise ValueError("No-batch missing snapshot mismatch")
    # Hash the recorded binding without constructing a filesystem-bound configuration.
    actual_digest = reconciliation_evidence_digest(
        None, _RecordedWorker(starting_batch, binding), launch, outcome, cp, weather,
    )
    if actual_digest != evidence_digest:
        raise ValueError("Reconciliation evidence digest mismatch")


def check(weather_path, checkpoint_path):
    findings = []

    with closing(readonly(weather_path)) as weather, \
         closing(readonly(checkpoint_path)) as cp:

        weather.execute("BEGIN")
        cp.execute("BEGIN")

        check_database(weather, "Weather")
        check_database(cp, "Checkpoint")

        checkpoints = cp.execute("""
            SELECT id,station_id,sensor_code,hour_utc,
                   status,remaining_missing
            FROM recovery_checkpoint
            ORDER BY id
        """).fetchall()

        if not checkpoints:
            findings.append((
                0,
                "REVIEW",
                "No checkpoints available to establish recovery history",
            ))

        for checkpoint_id, station, code, hour, status, recorded in checkpoints:

            if status == "RUNNING":
                findings.append((
                    checkpoint_id,
                    "HOLD",
                    "Interrupted attempt requires reconciliation",
                ))
                continue

            sensor = weather.execute("""
                SELECT id
                FROM sensor
                WHERE station_id=? AND code=?
            """, (station, code)).fetchone()

            if sensor is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Sensor mapping missing",
                ))
                continue

            observed = {
                ts for (ts,) in weather.execute("""
                    SELECT timestamp_utc
                    FROM sensor_observation
                    WHERE sensor_id=?
                      AND timestamp_utc>=?
                      AND timestamp_utc<?
                      AND source_resolution_minutes=1
                """, (sensor[0], hour, hour + 3600))
                if ts % 60 == 0
            }

            actual = len(
                set(range(hour, hour + 3600, 60))
                - observed
            )

            if actual != recorded:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Missing count mismatch: recorded={recorded}, actual={actual}",
                ))

            elif status == "COMPLETE" and actual != 0:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Completed checkpoint has missing observations",
                ))

        attempts = cp.execute("""
            SELECT id,checkpoint_id,attempt_number,
                   starting_batch_id,recovery_batch_id,
                   verified_inserted,status
            FROM recovery_attempt
            ORDER BY id
        """).fetchall()

        for (
            attempt_id,
            checkpoint_id,
            attempt_number,
            starting_batch,
            recovery_batch,
            verified_inserted,
            attempt_status,
        ) in attempts:

            if attempt_status == "STARTED":
                findings.append((
                    checkpoint_id,
                    "HOLD",
                    f"Attempt {attempt_id} requires reconciliation",
                ))
                continue

            if recovery_batch is None:
                reason = f"Attempt {attempt_id} missing recovery batch"
                if attempt_status == "FAILED" and cp.execute("""
                    SELECT 1 FROM sqlite_master
                    WHERE type='table' AND name='stage8_reconciliation_operation'
                """).fetchone() is not None:
                    try:
                        verify_reconciled_no_batch(weather, cp, checkpoint_id, attempt_id)
                    except ValueError as exc:
                        reason = f"Attempt {attempt_id} unverified no-batch closure: {exc}"
                    else:
                        continue
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    reason,
                ))
                continue

            if recovery_batch <= starting_batch:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Attempt {attempt_id} invalid batch ordering",
                ))
                continue

            checkpoint = cp.execute("""
                SELECT station_id,sensor_code,hour_utc,
                       attempt_count
                FROM recovery_checkpoint
                WHERE id=?
            """, (checkpoint_id,)).fetchone()

            if checkpoint is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Attempt checkpoint missing",
                ))
                continue

            station, code, hour, attempts_recorded = checkpoint

            if attempt_number > attempts_recorded:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Attempt number exceeds checkpoint count",
                ))
                continue

            start = datetime.fromtimestamp(
                hour, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            end = datetime.fromtimestamp(
                hour + 3540, timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            batch = weather.execute("""
                SELECT s.code,b.source_path,
                       b.selection_start,b.selection_end,
                       b.status,b.rows_inserted
                FROM import_batch b
                JOIN source_system s
                  ON s.id=b.source_system_id
                WHERE b.id=?
            """, (recovery_batch,)).fetchone()

            if batch is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Recovery batch {recovery_batch} missing",
                ))
                continue

            source, path, batch_start, batch_end, status, inserted = batch

            sensor = weather.execute("""
                SELECT id FROM sensor
                WHERE station_id=? AND code=?
            """, (station, code)).fetchone()

            if sensor is None:
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    "Recovery sensor mapping missing",
                ))
                continue

            actual_inserted = weather.execute("""
                SELECT COUNT(*)
                FROM sensor_observation
                WHERE import_batch_id=?
                  AND sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<?
                  AND source_resolution_minutes=1
            """, (
                recovery_batch,
                sensor[0],
                hour,
                hour + 3600,
            )).fetchone()[0]

            if (
                source != "METEOBRIDGE_LIVE_RECOVERY"
                or path != "meteobridge:database-ui:minute"
                or batch_start != start
                or batch_end != end
                or status.lower() != "completed"
                or inserted != verified_inserted
                or actual_inserted != verified_inserted
            ):
                findings.append((
                    checkpoint_id,
                    "REVIEW",
                    f"Recovery batch {recovery_batch} provenance mismatch",
                ))

    return findings


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--weather", required=True)
    parser.add_argument("--checkpoints", required=True)

    args = parser.parse_args()

    findings = check(
        args.weather,
        args.checkpoints,
    )

    print("===== HWS ROLLBACK READINESS =====")
    print("Mode: READ ONLY")

    if findings:
        for checkpoint_id, decision, reason in findings:
            print(
                f"Checkpoint {checkpoint_id}: "
                f"{decision}: {reason}"
            )

        print("ROLLBACK READINESS: REVIEW REQUIRED")
        raise SystemExit(2)

    print("PASS: No checkpoint inconsistencies detected")
    print("ROLLBACK READINESS: CONSISTENT")
    print("RESTORE AUTHORISATION: NOT GRANTED")
    print("RECOVERY EXECUTION: NOT AUTHORISED")
    print("No database changes")


if __name__ == "__main__":
    main()
