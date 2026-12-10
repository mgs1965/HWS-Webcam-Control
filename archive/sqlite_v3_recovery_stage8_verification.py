#!/usr/bin/env python3
"""Stage 8 recovery verification coordinator.

Read-only preparation. No recovery execution or finalisation.
"""

from sqlite_v3_recovery_production_evidence_coordinator import (
    assess,
)
from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage7_worker_finalise import validate_lock_lease
from sqlite_v3_recovery_stage8_config import (
    require_config, APPROVED_HOUR,
)
from sqlite_v3_recovery_stage8_registered import validate_registered_stage8

EXECUTION_ENABLED = False


def stopped_worker_fence(config, run):
    from sqlite_v3_recovery_stage8_subprocess import supervisor

    provider = supervisor(config)
    if provider.fixture != run.fixture:
        raise RuntimeError("Worker proof backend differs from durable binding")
    current_boot = provider.boot_id()
    manager = provider.activation_fence(run)
    same_boot = current_boot == run.worker_boot_id
    state = provider.snapshot(
        run.worker_unit, base=run.base, require_cgroup=same_boot,
    )
    if (
        state.boot_id != current_boot or (state.bus_id, state.manager_owner) != manager
        or state.main_pid != 0 or state.control_pid != 0
        or state.active_state not in ("inactive", "failed", "active")
        or state.sub_state not in ("dead", "failed", "exited")
    ):
        raise RuntimeError("Worker invocation remains active or uncertain")
    if same_boot and (
        (state.bus_id, state.manager_owner, state.invocation_id, state.cgroup,
         state.cgroup_identity, state.policy_digest) != (
            run.bus_id, run.manager_owner, run.worker_invocation_id, run.cgroup,
            run.cgroup_identity, run.policy_digest,
        )
        or state.populated != 0 or type(state.populated) is not int
    ):
        raise RuntimeError("Positive identity-bound empty subtree proof unavailable")
    if provider.activation_fence(run) != manager or provider.boot_id() != current_boot:
        raise RuntimeError("Worker activation fence changed")
    return state


def reconciliation_evidence_digest(
    config, run, launch_state, outcome, db, weather, *, terminal=None,
):
    from sqlite_v3_recovery_stage8_authorisation import canonical_digest

    checkpoint = db.execute("""
        SELECT id,station_id,sensor_code,hour_utc,attempt_count,terminal_failure,
               remaining_missing,inserted_total
        FROM recovery_checkpoint WHERE id=1
    """).fetchone()
    if checkpoint is None or any(type(n) is not int for n in checkpoint[-2:]):
        raise RuntimeError("Reconciliation checkpoint accounting invalid")
    checkpoint = list(checkpoint)
    if terminal == "COMPLETE":
        checkpoint[-2] += 1
        checkpoint[-1] -= 1
    return canonical_digest({
        "version": 1, "worker": run.as_dict(), "launch_state": launch_state,
        "outcome": outcome, "checkpoint": checkpoint,
        "snapshot": db.execute("""
            SELECT attempt_id,sensor_id,timestamp_utc,starting_collector_batch_id
            FROM recovery_attempt_missing_snapshot WHERE attempt_id=1
            ORDER BY sensor_id,timestamp_utc,starting_collector_batch_id
        """).fetchall(),
        "batches": weather.execute("""
            SELECT id,source_system_id,source_path,selection_start,selection_end,
                   status,rows_inserted
            FROM import_batch WHERE id>=? ORDER BY id
        """, (run.starting_batch,)).fetchall(),
        "sources": weather.execute(
            "SELECT id,code FROM source_system ORDER BY id"
        ).fetchall(),
        "sensors": weather.execute(
            "SELECT id,station_id,code FROM sensor ORDER BY id"
        ).fetchall(),
        "observations": weather.execute("""
            SELECT sensor_id,timestamp_utc,source_resolution_minutes,import_batch_id
            FROM sensor_observation
            WHERE (timestamp_utc>=? AND timestamp_utc<?) OR import_batch_id>?
            ORDER BY sensor_id,timestamp_utc,source_resolution_minutes
        """, (APPROVED_HOUR, APPROVED_HOUR + 3600, run.starting_batch)).fetchall(),
    })


def assess_reconciliation(config, lease, lock_path, *, action=None):
    """Read-only proposal; a result never grants permission to mutate."""
    from contextlib import closing
    from sqlite_v3_recovery_stage8_registered import require_worker_run
    from sqlite_v3_recovery_stage8_lifecycle import require_claim

    config = require_config(config)
    validate_lock_lease(lease, lock_path)
    if lock_path != config.lock:
        raise RuntimeError("Rehearsal lock mismatch")
    if action not in (None, "COMPLETE", "FAILED", "ABORT_NO_BATCH"):
        raise ValueError("Invalid proposed reconciliation action")
    with closing(config.connect("weather")) as weather, closing(
        config.connect("checkpoints")
    ) as db:
        weather.execute("BEGIN")
        db.execute("BEGIN")
        require_claim(db, config)
        run, launch_state, outcome = require_worker_run(db, config)
        stopped_worker_fence(config, run)
        classified = reconcile_stage8(
            config, lease, lock_path, expected_starting_batch=run.starting_batch,
        )
        if classified["decision"] == "BATCH":
            verify_stage8(config, classified["batch_id"], lease, lock_path)
            proposed = "COMPLETE"
        elif action == "ABORT_NO_BATCH":
            proposed = "ABORT_NO_BATCH"
        elif outcome == "FAILED":
            proposed = "FAILED"
        else:
            proposed = "REVIEW"
        if action is not None and proposed != action:
            raise RuntimeError("Proposed action incompatible with worker/batch evidence")
        digest = reconciliation_evidence_digest(
            config, run, launch_state, outcome, db, weather,
        )
        stopped_worker_fence(config, run)
    config.validate()
    validate_lock_lease(lease, lock_path)
    return {
        "decision": "REVIEW", "reason": "Separate consumed reconciliation grant required",
        "proposed_action": proposed, "batch_id": classified["batch_id"],
        "evidence_digest": digest, "run": run, "execution_enabled": False,
    }


def reconcile_stage8(config, lease, lock_path, *, expected_starting_batch=None):
    """Classify a stopped worker without inferring failure from its exit code."""

    config = require_config(config)
    registered = validate_registered_stage8(
        lease, lock_path, config, before_execution=False,
        expected_starting_batch=expected_starting_batch,
    )
    starting_batch = registered["starting_batch"]
    with config.connect("weather") as db:
        db.execute("BEGIN")
        latest = db.execute("SELECT MAX(id) FROM import_batch").fetchone()[0]
        batches = db.execute(
            "SELECT id FROM import_batch WHERE id>? ORDER BY id",
            (starting_batch,),
        ).fetchall()
        if batches:
            if len(batches) != 1:
                raise RuntimeError("Ambiguous post-attempt recovery batches")
            validate_registered_stage8(
                lease, lock_path, config, before_execution=False,
                expected_starting_batch=starting_batch,
            )
            return {"decision": "BATCH", "batch_id": batches[0][0]}

        if type(latest) is not int or latest != starting_batch:
            raise RuntimeError("NO_BATCH batch history invalid or changed; review required")

        sensors = db.execute(
            "SELECT id FROM sensor WHERE station_id=0 AND code='th0temp'"
        ).fetchall()
        if len(sensors) != 1:
            raise RuntimeError("Sensor identity mismatch")
        sensor_id = sensors[0][0]
        observations = db.execute("""
            SELECT timestamp_utc FROM sensor_observation
            WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?
              AND source_resolution_minutes=1
        """, (sensor_id, APPROVED_HOUR, APPROVED_HOUR + 3600)).fetchall()
        expected = set(range(APPROVED_HOUR, APPROVED_HOUR + 3600, 60))
        expected.remove(APPROVED_HOUR + 24 * 60)
        if len(observations) != 59 or {row[0] for row in observations} != expected:
            raise RuntimeError("NO_BATCH missing-observation evidence changed")

    with config.connect("checkpoints") as db:
        snapshot = db.execute("""
            SELECT sensor_id,timestamp_utc,starting_collector_batch_id
            FROM recovery_attempt_missing_snapshot WHERE attempt_id=1
        """).fetchall()
    if (
        len(snapshot) != 1
        or snapshot[0][:2] != (sensor_id, APPROVED_HOUR + 24 * 60)
        or type(snapshot[0][2]) is not int
        or not 0 <= snapshot[0][2] <= starting_batch
    ):
        raise RuntimeError("NO_BATCH snapshot identity mismatch")
    validate_registered_stage8(
        lease, lock_path, config, before_execution=False,
        expected_starting_batch=starting_batch,
    )
    return {"decision": "NO_BATCH", "batch_id": None}


def verify_stage8(config, recovery_batch_id, lease, lock_path):
    config = require_config(config)
    registered = validate_registered_stage8(
        lease, lock_path, config, before_execution=False,
    )
    starting_batch = registered["starting_batch"]
    if type(recovery_batch_id) is not int or recovery_batch_id <= starting_batch:
        raise ValueError("Invalid recovery batch ID")
    reconciliation = reconcile_stage8(
        config, lease, lock_path, expected_starting_batch=starting_batch,
    )
    if reconciliation != {"decision": "BATCH", "batch_id": recovery_batch_id}:
        raise RuntimeError("Recovery batch does not belong to approved attempt")
    result = assess(
        weather_path=config.weather,
        checkpoint_path=config.checkpoints,
        checkpoint_id=1,
        attempt_id=1,
        recovery_batch_id=recovery_batch_id,
        before=1,
        attempts=1,
    )
    with config.connect("weather") as db:
        count = db.execute("""
            SELECT COUNT(*) FROM sensor_observation WHERE import_batch_id=?
        """, (recovery_batch_id,)).fetchone()[0]
        observations = db.execute("""
            SELECT o.timestamp_utc
            FROM sensor_observation o JOIN sensor s ON s.id=o.sensor_id
            WHERE s.station_id=0 AND s.code='th0temp'
              AND o.timestamp_utc>=? AND o.timestamp_utc<?
              AND o.source_resolution_minutes=1
        """, (APPROVED_HOUR, APPROVED_HOUR + 3600)).fetchall()
    evidence = result["evidence"]
    if (
        result["execution_enabled"] is not False
        or result["decision"].status != "COMPLETE"
        or evidence["recovery_inserted"] != 1
        or evidence["other_inserted"] != 0
        or evidence["remaining_missing"] != 0
        or evidence["snapshot_count"] != 1
        or count != 1
        or len(observations) != 60
        or {row[0] for row in observations} != set(
            range(APPROVED_HOUR, APPROVED_HOUR + 3600, 60)
        )
    ):
        raise RuntimeError("Stage 8 recovery evidence incomplete")
    validate_registered_stage8(
        lease, lock_path, config, before_execution=False,
        expected_starting_batch=starting_batch,
    )
    return result


def prepare_verification(recovery_batch_id, config=None):
    """Assess registered Stage 8 recovery evidence under lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    if (
        not isinstance(recovery_batch_id, int)
        or isinstance(recovery_batch_id, bool)
        or recovery_batch_id <= 0
    ):
        raise ValueError("Invalid recovery batch ID")

    config = require_config(config)
    lock = config.lock

    with execution_lock(lock) as lease:
        result = verify_stage8(config, recovery_batch_id, lease, lock)

        if result["execution_enabled"] is not False:
            raise RuntimeError("Unsafe verification result")

        lease.require_active()

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "recovery_batch_id": recovery_batch_id,
            "evidence": result["evidence"],
            "decision": result["decision"],
            "execution_enabled": False,
            "mode": "STAGE8_VERIFICATION_ONLY",
        }
