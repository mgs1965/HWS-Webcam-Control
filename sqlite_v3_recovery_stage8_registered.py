#!/usr/bin/env python3
"""Stage 8 registered clone attempt validation.

Read-only. No recovery execution.
"""

from sqlite_v3_recovery_stage8_config import (
    require_config,
    APPROVED_HOUR,
    APPROVED_SENSOR,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

EXECUTION_ENABLED = False


def register_worker_run(db, config, starting_batch):
    import json
    from sqlite_v3_recovery_stage8_authorisation import canonical_digest
    from sqlite_v3_recovery_stage8_subprocess import capture_worker_run

    run = capture_worker_run(config, starting_batch)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stage8_worker_run(
            execution_id TEXT PRIMARY KEY
                REFERENCES stage8_execution_claim(authorisation_id),
            attempt_id INTEGER NOT NULL UNIQUE CHECK(attempt_id=1),
            version INTEGER NOT NULL CHECK(version=1),
            run_id TEXT NOT NULL UNIQUE,
            binding TEXT NOT NULL,
            binding_digest TEXT NOT NULL,
            launch_state TEXT NOT NULL CHECK(launch_state IN ('REGISTERED','LAUNCH_INTENT')),
            outcome TEXT NOT NULL CHECK(outcome IN ('UNKNOWN','SUCCESS','FAILED'))
        )
    """)
    value = run.as_dict()
    db.execute("""
        INSERT INTO stage8_worker_run VALUES(?,1,1,?,?,?,'REGISTERED','UNKNOWN')
    """, (config.authorisation_id, run.run_id, json.dumps(value, sort_keys=True),
          canonical_digest(value)))
    return run


def require_worker_run(db, config, *, expected_starting_batch=None):
    from sqlite_v3_recovery_stage8_authorisation import canonical_digest
    from sqlite_v3_recovery_stage8_config import WorkerRun, reconciliation_code_digest
    from sqlite_v3_recovery_stage8_subprocess import EXPECTED_HASH

    if db.execute("""
        SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage8_worker_run'
    """).fetchone() is None:
        raise RuntimeError("Legacy attempt lacks durable worker binding; review required")
    row = db.execute("""
        SELECT version,run_id,binding,binding_digest,launch_state,outcome
        FROM stage8_worker_run WHERE execution_id=? AND attempt_id=1
    """, (config.authorisation_id,)).fetchone()
    if row is None:
        raise RuntimeError("Durable worker binding required")
    run = WorkerRun.parse(row[2])
    starting_batch = read_starting_batch(db, expected_starting_batch=expected_starting_batch)
    if (
        row[:2] != (1, run.run_id) or row[3] != canonical_digest(run.as_dict())
        or row[4] not in ("REGISTERED", "LAUNCH_INTENT")
        or row[5] not in ("UNKNOWN", "SUCCESS", "FAILED")
        or (row[4] == "REGISTERED" and row[5] != "UNKNOWN")
        or (run.execution_id, run.base, run.identities, run.starting_batch) != (
            config.authorisation_id, str(config.base), config._identities, starting_batch,
        )
        or run.code_digest != reconciliation_code_digest()
        or run.engine_digest != EXPECTED_HASH
    ):
        raise RuntimeError("Durable worker binding changed; review required")
    if run.fixture:
        config.require_fixture()
    return run, row[4], row[5]


def record_launch_intent(config, lease, starting_batch):
    from sqlite_v3_recovery_stage8_lifecycle import require_claim, require_mutation
    from sqlite_v3_recovery_stage8_subprocess import validate_worker_binding

    require_mutation(config)
    validate_lock_lease(lease, config.lock)
    with config.connect("checkpoints", writable=True) as db:
        db.execute("BEGIN IMMEDIATE")
        require_claim(db, config, expected_starting_batch=starting_batch)
        run, state, _ = require_worker_run(
            db, config, expected_starting_batch=starting_batch,
        )
        if state != "REGISTERED":
            raise RuntimeError("Worker launch intent already consumed")
        validate_worker_binding(config, run)
        updated = db.execute("""
            UPDATE stage8_worker_run SET launch_state='LAUNCH_INTENT'
            WHERE execution_id=? AND launch_state='REGISTERED'
        """, (config.authorisation_id,))
        if updated.rowcount != 1:
            raise RuntimeError("Worker launch intent rejected")
        config.validate()
        validate_lock_lease(lease, config.lock)


def record_worker_outcome(config, lease, outcome):
    from sqlite_v3_recovery_stage8_lifecycle import require_claim, require_mutation

    require_mutation(config)
    code = outcome.get("returncode")
    result = "UNKNOWN" if type(code) is not int else "SUCCESS" if code == 0 else "FAILED"
    validate_lock_lease(lease, config.lock)
    with config.connect("checkpoints", writable=True) as db:
        db.execute("BEGIN IMMEDIATE")
        require_claim(db, config)
        require_worker_run(db, config)
        updated = db.execute("""
            UPDATE stage8_worker_run SET outcome=?
            WHERE execution_id=? AND launch_state='LAUNCH_INTENT' AND outcome='UNKNOWN'
        """, (result, config.authorisation_id))
        if updated.rowcount != 1:
            raise RuntimeError("Worker outcome update rejected")
        config.validate()
        validate_lock_lease(lease, config.lock)


def read_starting_batch(db, *, expected_starting_batch=None):
    """Read the fixed attempt's boundary and enforce any durable execution pin."""
    row = db.execute("""
        SELECT starting_batch_id FROM recovery_attempt
        WHERE id=1 AND checkpoint_id=1
    """).fetchone()
    if row is None or type(row[0]) is not int or row[0] <= 0:
        raise RuntimeError("Registered starting batch must be a positive integer")
    starting_batch = row[0]
    if db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='stage8_execution_claim'
    """).fetchone() is not None:
        columns = {
            entry[1] for entry in db.execute("PRAGMA table_info(stage8_execution_claim)")
        }
        if "starting_batch_id" not in columns:
            raise RuntimeError("Unpinned legacy Stage 8 claim requires manual review")
        claims = db.execute("""
            SELECT starting_batch_id FROM stage8_execution_claim WHERE attempt_id=1
        """).fetchall()
        if claims and (
            len(claims) != 1
            or type(claims[0][0]) is not int
            or claims[0][0] != starting_batch
        ):
            raise RuntimeError("Registered starting batch changed after execution claim")
    if expected_starting_batch is not None:
        if type(expected_starting_batch) is not int or expected_starting_batch <= 0:
            raise ValueError("Expected starting batch must be a positive integer")
        if starting_batch != expected_starting_batch:
            raise RuntimeError("Registered starting batch changed during attempt")
    return starting_batch


def validate_registered_stage8(
    lease, lock_path, config=None, *,
    before_execution=True, expected_starting_batch=None,
):
    """Validate exact registered Stage 8 attempt under lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    validate_lock_lease(lease, lock_path)
    config = require_config(config)
    if config.lock != lease.path:
        raise RuntimeError("Rehearsal lock mismatch")

    with config.connect("checkpoints") as db:
        row = db.execute("""
            SELECT c.station_id,c.sensor_code,c.hour_utc,
                   c.status,c.remaining_missing,c.attempt_count,
                   a.status,a.attempt_number,
                   a.starting_batch_id,a.recovery_batch_id,
                   c.terminal_failure
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
            WHERE c.id=1 AND a.id=1
        """).fetchone()

        snapshot = db.execute("""
            SELECT timestamp_utc
            FROM recovery_attempt_missing_snapshot
            WHERE attempt_id=1
        """).fetchall()
        starting_batch = read_starting_batch(
            db, expected_starting_batch=expected_starting_batch,
        )

    expected = (
        0, APPROVED_SENSOR, APPROVED_HOUR,
        "RUNNING", 1, 1,
        "STARTED", 1, starting_batch, None, 0,
    )

    if row != expected:
        raise RuntimeError("Registered attempt identity mismatch")

    if snapshot != [(APPROVED_HOUR + 24 * 60,)]:
        raise RuntimeError("Missing snapshot mismatch")

    with config.connect("weather") as db:
        latest = db.execute(
            "SELECT COALESCE(MAX(id),0) FROM import_batch"
        ).fetchone()[0]

    if before_execution and (type(latest) is not int or latest != starting_batch):
        raise RuntimeError("Recovery batch boundary changed")

    validate_lock_lease(lease, lock_path)

    return {
        "checkpoint_id": 1,
        "attempt_id": 1,
        "starting_batch": starting_batch,
        "missing": 1,
        "execution_enabled": False,
    }
