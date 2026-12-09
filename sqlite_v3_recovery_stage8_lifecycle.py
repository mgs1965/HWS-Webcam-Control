#!/usr/bin/env python3
"""Stage 8 controlled clone recovery lifecycle.

Real execution and finalisation remain disabled by default.
Every execution consumes a durable clone-bound authorisation claim first.
"""

import sqlite3
import subprocess
import threading
from contextlib import closing
from dataclasses import dataclass

from sqlite_v3_recovery_stage8_authorisation import ReconciliationGrant
from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage7_worker_finalise import validate_lock_lease
from sqlite_v3_recovery_stage8_config import require_config
from sqlite_v3_recovery_stage8_subprocess import prepare_subprocess
from sqlite_v3_recovery_stage8_registered import (
    read_starting_batch, validate_registered_stage8,
)
from sqlite_v3_recovery_stage8_verification import reconcile_stage8, verify_stage8

EXECUTION_ENABLED = False
_RECONCILIATION_ATTEMPTS: set[str] = set()
_RECONCILIATION_LOCK = threading.Lock()


def prepare_lifecycle(config=None):
    """Validate the registered Stage 8 attempt under one lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    config = require_config(config)
    lock = config.lock

    with execution_lock(lock) as lease:
        registered = validate_registered_stage8(lease, lock, config)
        prepared = prepare_subprocess(lease, lock, config)
        validate_registered_stage8(
            lease, lock, config,
            expected_starting_batch=registered["starting_batch"],
        )

        if prepared["execution_enabled"] is not False:
            raise RuntimeError("Unsafe subprocess preparation")

        lease.require_active()

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "starting_batch": registered["starting_batch"],
            "command": prepared["command"],
            "execution_enabled": False,
            "mode": "STAGE8_LIFECYCLE_VALIDATION_ONLY",
        }


def execute_mock_lifecycle(runner=None, config=None):
    """Run the same transitions with an explicitly supplied fixture runner."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    config = require_config(config).require_fixture()
    return _execute_lifecycle(config, runner=runner)


def identify_recovery_batch(config=None, lease=None, lock_path=None):
    """Identify one committed Stage 8 recovery batch, read-only."""

    result = reconcile_stage8(config, lease, lock_path)
    if result["decision"] != "BATCH":
        raise RuntimeError("Expected one committed Stage 8 recovery batch")
    return result["batch_id"]


def verify_recovery_evidence(recovery_batch_id, lease, lock_path, config=None):
    """Verify genuine Stage 8 recovery evidence under an active lock."""

    result = verify_stage8(config, recovery_batch_id, lease, lock_path)

    validate_lock_lease(lease, lock_path)

    if result["execution_enabled"] is not False:
        raise RuntimeError("Unsafe evidence assessment")

    decision = result["decision"]

    if decision.status != "COMPLETE":
        raise RuntimeError("Recovery evidence not complete")

    if decision.inserted != 1 or decision.remaining != 0:
        raise RuntimeError("Unexpected recovery accounting")

    return {
        "recovery_batch_id": recovery_batch_id,
        "evidence": result["evidence"],
        "decision": decision,
        "execution_enabled": False,
        "mode": "STAGE8_EVIDENCE_VERIFICATION_ONLY",
    }


FINALISATION_ENABLED = False


def finalise_verified_stage8(recovery_batch_id, lease, lock_path, config=None):
    """Finalise a verified Stage 8 clone recovery atomically."""

    if not FINALISATION_ENABLED:
        raise RuntimeError("Stage 8 finalisation disabled")

    return _finalise_verified(recovery_batch_id, lease, lock_path, config)


def _finalise_verified(
    recovery_batch_id, lease, lock_path, config, *, expected_starting_batch=None,
    reconciliation=None,
):
    from sqlite_v3_recovery_production_finalise import finalise_production

    config = require_config(config)
    require_mutation(config, reconciliation, lease=lease)
    validate_lock_lease(lease, config.lock)
    if lock_path != config.lock:
        raise RuntimeError("Rehearsal lock mismatch")
    with config.connect("weather", writable=True) as weather:
        weather.execute("BEGIN IMMEDIATE")
        with config.connect("checkpoints", writable=True) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                require_claim(
                    db, config, expected_starting_batch=expected_starting_batch,
                )
                if reconciliation is not None:
                    reconciliation.validate(config, lease, db=db, weather=weather)
                verified = verify_recovery_evidence(
                    recovery_batch_id, lease, lock_path, config,
                )
                evidence = verified["evidence"]
                decision = finalise_production(
                    db,
                    checkpoint_id=1,
                    attempt_id=1,
                    batch_id=recovery_batch_id,
                    before=1,
                    after=evidence["remaining_missing"],
                    recovery_inserted=evidence["recovery_inserted"],
                    other_inserted=evidence["other_inserted"],
                    other_verified=True,
                )
                finish_claim(db, config, decision.status)
                if reconciliation is not None:
                    reconciliation.record_operation(db, decision.status)
                    reconciliation.validate(
                        config, lease, db=db, weather=weather, terminal=decision.status,
                    )
                config.validate()
                validate_lock_lease(lease, lock_path)
                db.commit()
            except BaseException:
                db.rollback()
                raise

    config.validate()
    validate_lock_lease(lease, lock_path)

    return {
        "status": decision.status,
        "remaining": decision.remaining,
        "recovery_inserted": decision.inserted,
        "batch_id": recovery_batch_id,
    }


def execute_verified_stage8_lifecycle(config=None):
    """Controlled Stage 8 clone lifecycle, disabled by default."""

    if not EXECUTION_ENABLED:
        raise RuntimeError(
            "Stage 8 real clone execution remains disabled"
        )

    if not FINALISATION_ENABLED:
        raise RuntimeError(
            "Stage 8 finalisation remains disabled"
        )

    return _execute_lifecycle(require_config(config))


def execute_single_use_stage8(config=None):
    """Single-process Stage 8 clone activation."""

    import sqlite_v3_recovery_stage8_subprocess as subprocess_guard

    from sqlite_v3_recovery_stage8_guarded_handoff import (
        validate_stage8_service_boundary,
    )

    global EXECUTION_ENABLED
    global FINALISATION_ENABLED

    if (
        EXECUTION_ENABLED
        or FINALISATION_ENABLED
        or subprocess_guard.EXECUTION_ENABLED
    ):
        raise RuntimeError("Stage 8 execution already enabled")

    # Authorisation must pass before enabling any execution flag.
    config = require_config(config)
    boundary = validate_stage8_service_boundary(config)

    if (
        boundary["authorised"] is not True
        or boundary["execution_enabled"] is not False
    ):
        raise RuntimeError("Invalid Stage 8 authorisation")

    try:
        EXECUTION_ENABLED = True
        FINALISATION_ENABLED = True
        subprocess_guard.EXECUTION_ENABLED = True

        return execute_verified_stage8_lifecycle(config)

    finally:
        subprocess_guard.EXECUTION_ENABLED = False
        FINALISATION_ENABLED = False
        EXECUTION_ENABLED = False


def claim_authorisation(config, lease, *, expected_starting_batch=None):
    """Commit a fail-closed claim before invoking any runner.

    Crashes and failed workers consume the claim too; a retry needs a separately
    approved new attempt, never reuse of this authorisation.
    """
    require_mutation(config)
    validate_lock_lease(lease, config.lock)
    with config.connect("checkpoints", writable=True) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='stage8_execution_claim'
        """).fetchone() is not None:
            if db.execute("""
                SELECT 1 FROM stage8_execution_claim
                WHERE authorisation_id=? OR attempt_id=1
            """, (config.authorisation_id,)).fetchone() is not None:
                raise RuntimeError("Stage 8 authorisation replay or duplicate execution")
        registered = validate_registered_stage8(
            lease, config.lock, config,
            expected_starting_batch=expected_starting_batch,
        )
        starting_batch = registered["starting_batch"]
        db.execute("""
            CREATE TABLE IF NOT EXISTS stage8_execution_claim(
                authorisation_id TEXT PRIMARY KEY,
                attempt_id INTEGER NOT NULL UNIQUE,
                rehearsal_base TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('CLAIMED','COMPLETE','FAILED')),
                starting_batch_id INTEGER NOT NULL
                    CHECK(typeof(starting_batch_id)='integer' AND starting_batch_id>0)
            )
        """)
        try:
            db.execute(
                """INSERT INTO stage8_execution_claim
                   (authorisation_id,attempt_id,rehearsal_base,state,starting_batch_id)
                   VALUES (?,1,?,'CLAIMED',?)""",
                (config.authorisation_id, str(config.base), starting_batch),
            )
        except sqlite3.IntegrityError as exc:
            raise RuntimeError("Stage 8 authorisation replay or duplicate execution") from exc
        from sqlite_v3_recovery_stage8_registered import register_worker_run
        register_worker_run(db, config, starting_batch)
        config.validate()
        validate_lock_lease(lease, config.lock)

    config.validate()


def require_claim(db, config, *, expected_starting_batch=None):
    if db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='stage8_execution_claim'
    """).fetchone() is None:
        raise RuntimeError("Active single-use authorisation claim required")
    starting_batch = read_starting_batch(
        db, expected_starting_batch=expected_starting_batch,
    )
    row = db.execute("""
        SELECT attempt_id,rehearsal_base,state,starting_batch_id
        FROM stage8_execution_claim
        WHERE authorisation_id=?
    """, (config.authorisation_id,)).fetchone()
    if row != (1, str(config.base), "CLAIMED", starting_batch):
        raise RuntimeError("Active single-use authorisation claim required")
    return starting_batch


def finish_claim(db, config, status):
    require_claim(db, config)
    updated = db.execute("""
        UPDATE stage8_execution_claim SET state=?
        WHERE authorisation_id=? AND state='CLAIMED'
    """, (status, config.authorisation_id))
    if updated.rowcount != 1:
        raise RuntimeError("Authorisation completion rejected")


def require_mutation(config, reconciliation=None, *, lease=None):
    """Disabled execution flags permit writes only to disposable test fixtures."""
    if reconciliation is not None:
        import sqlite_v3_recovery_stage8_subprocess as worker
        import sqlite_v3_recovery_stage8_failure as failure
        if type(reconciliation) is not ReconciliationContext:
            raise RuntimeError("Concrete reconciliation context required")
        if EXECUTION_ENABLED or FINALISATION_ENABLED or worker.EXECUTION_ENABLED or failure.TRANSITION_ENABLED:
            raise RuntimeError("Reconciliation cannot enable execution/finalisation")
        reconciliation.validate(config, lease)
        return
    if not (EXECUTION_ENABLED and FINALISATION_ENABLED):
        config.require_fixture()


@dataclass(frozen=True)
class ReconciliationContext:
    grant: ReconciliationGrant
    invocation_id: str

    def validate(self, config, lease, *, db=None, weather=None, terminal=None):
        from sqlite_v3_recovery_stage8_authorisation import (
            ReconciliationGrant, verify_reconciliation_receipt,
        )
        from sqlite_v3_recovery_stage8_config import reconciliation_code_digest
        from sqlite_v3_recovery_stage8_registered import require_worker_run
        from sqlite_v3_recovery_stage8_subprocess import supervisor
        from sqlite_v3_recovery_stage8_verification import (
            reconciliation_evidence_digest, stopped_worker_fence,
        )

        config = require_config(config)
        validate_lock_lease(lease, config.lock)
        if type(self.grant) is not ReconciliationGrant:
            raise RuntimeError("Typed reconciliation grant required")
        grant = self.grant
        if db is None or weather is None:
            if terminal is not None:
                raise RuntimeError("Terminal validation requires held transactions")
            with closing(config.connect("weather")) as read_weather, closing(
                config.connect("checkpoints")
            ) as read_db:
                read_weather.execute("BEGIN")
                read_db.execute("BEGIN")
                return self.validate(config, lease, db=read_db, weather=read_weather)
        run, launch_state, outcome = require_worker_run(db, config)
        if (
            (grant.execution_id, grant.run_id, grant.base, grant.identities,
             grant.starting_batch, grant.worker_boot_id, grant.worker_unit,
             grant.worker_invocation_id) != (
                config.authorisation_id, run.run_id, run.base, run.identities,
                run.starting_batch, run.worker_boot_id, run.worker_unit,
                run.worker_invocation_id,
            )
        ):
            raise RuntimeError("Reconciliation grant/worker binding mismatch")
        if terminal is None:
            require_claim(db, config, expected_starting_batch=run.starting_batch)
            validate_registered_stage8(
                lease, config.lock, config, before_execution=False,
                expected_starting_batch=run.starting_batch,
            )
        else:
            if terminal != ("COMPLETE" if grant.action == "COMPLETE" else "FAILED"):
                raise RuntimeError("Reconciliation terminal action changed")
            claim = db.execute("""
                SELECT state,rehearsal_base,starting_batch_id
                FROM stage8_execution_claim WHERE authorisation_id=? AND attempt_id=1
            """, (config.authorisation_id,)).fetchone()
            attempt = db.execute("""
                SELECT c.status,a.status,a.recovery_batch_id FROM recovery_checkpoint c
                JOIN recovery_attempt a ON a.checkpoint_id=c.id WHERE c.id=1 AND a.id=1
            """).fetchone()
            if claim != (terminal, run.base, run.starting_batch) or attempt != (
                terminal, terminal, grant.batch_id,
            ):
                raise RuntimeError("Reconciliation terminal accounting changed")
            accounting = db.execute("""
                SELECT c.remaining_missing,c.attempt_count,c.terminal_failure,c.next_retry_at,
                       a.attempt_number,a.starting_batch_id,a.verified_inserted,a.remaining_missing
                FROM recovery_checkpoint c JOIN recovery_attempt a ON a.checkpoint_id=c.id
                WHERE c.id=1 AND a.id=1
            """).fetchone()
            if (
                accounting[:6] != (
                    0 if terminal == "COMPLETE" else 1, 1, 0, None, 1, run.starting_batch,
                )
                or (terminal == "COMPLETE" and accounting[6:] != (1, 0))
            ):
                raise RuntimeError("Reconciliation terminal accounting changed")
            operation = db.execute("""
                SELECT version,execution_id,run_id,grant_digest,evidence_digest,
                       action,outcome,invocation_id,supersedes
                FROM stage8_reconciliation_operation WHERE operation_id=?
            """, (grant.operation_id,)).fetchone()
            if operation != (
                1, grant.execution_id, grant.run_id, grant.digest, grant.evidence_digest,
                grant.action, terminal, self.invocation_id, grant.supersedes,
            ):
                raise RuntimeError("Reconciliation operation audit changed")
        state = stopped_worker_fence(config, run)
        caller = supervisor(config).self_snapshot(
            f"hws-stage8-reconcile-{grant.operation_id}.service", base=run.base, grant=grant,
        )
        if (
            caller.invocation_id != self.invocation_id or caller.boot_id != state.boot_id
            or (caller.bus_id, caller.manager_owner) != (state.bus_id, state.manager_owner)
            or caller.invocation_id == run.worker_invocation_id
            or caller.cgroup == run.cgroup or caller.cgroup.startswith(run.cgroup + "/")
        ):
            raise RuntimeError("Reconciler invocation/containment mismatch")
        verify_reconciliation_receipt(
            grant, invocation_id=self.invocation_id, boot_id=state.boot_id,
            code_digest=reconciliation_code_digest(), launch_digest=caller.launch_digest,
        )
        if grant.evidence_digest != reconciliation_evidence_digest(
            config, run, launch_state, outcome, db, weather, terminal=terminal,
        ):
            raise RuntimeError("Reconciliation evidence changed")
        if grant.action == "FAILED" and outcome != "FAILED":
            raise RuntimeError("Trusted failed worker outcome required")
        latest = stopped_worker_fence(config, run)
        verify_reconciliation_receipt(
            grant, invocation_id=self.invocation_id, boot_id=latest.boot_id,
            code_digest=reconciliation_code_digest(), launch_digest=caller.launch_digest,
        )
        validate_lock_lease(lease, config.lock)
        config.validate()
        return run

    def record_operation(self, db, status):
        grant = self.grant
        db.execute("""
            CREATE TABLE IF NOT EXISTS stage8_reconciliation_operation(
                operation_id TEXT PRIMARY KEY,
                version INTEGER NOT NULL CHECK(version=1),
                execution_id TEXT NOT NULL REFERENCES stage8_execution_claim(authorisation_id),
                run_id TEXT NOT NULL REFERENCES stage8_worker_run(run_id),
                grant_digest TEXT NOT NULL,
                evidence_digest TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('COMPLETE','FAILED','ABORT_NO_BATCH')),
                outcome TEXT NOT NULL CHECK(outcome IN ('COMPLETE','FAILED')),
                invocation_id TEXT NOT NULL,
                supersedes TEXT,
                applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            INSERT INTO stage8_reconciliation_operation(
                operation_id,version,execution_id,run_id,grant_digest,evidence_digest,
                action,outcome,invocation_id,supersedes
            ) VALUES(?,1,?,?,?,?,?,?,?,?)
        """, (grant.operation_id, grant.execution_id, grant.run_id, grant.digest,
              grant.evidence_digest, grant.action, status, self.invocation_id, grant.supersedes))


def reconcile_only(config, lease, lock_path, grant):
    from sqlite_v3_recovery_stage8_subprocess import supervisor
    from sqlite_v3_recovery_stage8_verification import assess_reconciliation
    from sqlite_v3_recovery_stage8_failure import _transition_failed

    config = require_config(config)
    if type(grant) is not ReconciliationGrant:
        raise RuntimeError("Typed reconciliation grant required")
    if lock_path != config.lock:
        raise RuntimeError("Reconciliation lock mismatch")
    validate_lock_lease(lease, lock_path)
    # The root ledger blocks new invocations; this latch also blocks in-process retries.
    with _RECONCILIATION_LOCK:
        if grant.operation_id in _RECONCILIATION_ATTEMPTS:
            raise RuntimeError("Reconciliation operation already attempted in this invocation")
        _RECONCILIATION_ATTEMPTS.add(grant.operation_id)
    caller = supervisor(config).self_snapshot(
        f"hws-stage8-reconcile-{grant.operation_id}.service", base=str(config.base), grant=grant,
    )
    context = ReconciliationContext(grant, caller.invocation_id)
    require_mutation(config, context, lease=lease)
    proposal = assess_reconciliation(config, lease, lock_path, action=grant.action)
    if proposal["evidence_digest"] != grant.evidence_digest or proposal["batch_id"] != grant.batch_id:
        raise RuntimeError("Reconciliation grant does not match assessed evidence")
    if grant.action == "COMPLETE":
        return _finalise_verified(
            grant.batch_id, lease, lock_path, config,
            expected_starting_batch=grant.starting_batch, reconciliation=context,
        )
    return _transition_failed(
        config, lease, lock_path, expected_starting_batch=grant.starting_batch,
        reconciliation=context,
    )


def _execute_lifecycle(config, runner=None):
    from sqlite_v3_recovery_stage8_subprocess import (
        execute_guarded_mock, run_guarded_subprocess,
    )
    from sqlite_v3_recovery_stage8_failure import _transition_failed

    with execution_lock(config.lock) as lease:
        registered = validate_registered_stage8(lease, config.lock, config)
        starting_batch = registered["starting_batch"]
        if reconcile_stage8(
            config, lease, config.lock, expected_starting_batch=starting_batch,
        )["decision"] != "NO_BATCH":
            raise RuntimeError("Attempt already has a recovery batch")
        # Validate engine identity before consuming authorisation.
        if runner is not None:
            prepare_subprocess(
                lease, config.lock, config, expected_starting_batch=starting_batch,
            )
        else:
            from sqlite_v3_recovery_stage8_service_authorisation import (
                check_service_authorisation,
            )
            from sqlite_v3_recovery_stage8_subprocess import (
                prepare_subprocess_for_execution,
            )
            check_service_authorisation(config)
            prepare_subprocess_for_execution(
                lease, config.lock, config, expected_starting_batch=starting_batch,
            )
        claim_authorisation(
            config, lease, expected_starting_batch=starting_batch,
        )
        try:
            if runner is not None:
                outcome = execute_guarded_mock(
                    lease, config.lock, runner=runner, config=config,
                    expected_starting_batch=starting_batch,
                )
            else:
                outcome = run_guarded_subprocess(
                    lease, config.lock, config, expected_starting_batch=starting_batch,
                )
        except subprocess.TimeoutExpired:
            if runner is None:
                raise
            outcome = {
                "status": "RECONCILIATION_REQUIRED",
                "returncode": None, "timed_out": True,
            }
        except OSError as exc:
            if runner is None:
                # Only the subprocess adapter can prove Popen failed before
                # spawning. Cleanup errors must leave the attempt unresolved.
                raise
            outcome = {
                "status": "RECONCILIATION_REQUIRED",
                "returncode": None, "launch_error": str(exc),
            }
        validate_lock_lease(lease, config.lock)
        from sqlite_v3_recovery_stage8_registered import record_worker_outcome
        record_worker_outcome(config, lease, outcome)
        reconciliation = reconcile_stage8(
            config, lease, config.lock, expected_starting_batch=starting_batch,
        )
        if reconciliation["decision"] == "NO_BATCH":
            if outcome["status"] == "VERIFY_REQUIRED":
                raise RuntimeError("Successful subprocess produced no recovery batch")
            failed = _transition_failed(
                config, lease, config.lock, expected_starting_batch=starting_batch,
            )
            return {**failed, "subprocess": outcome, "execution_enabled": False}
        batch_id = reconciliation["batch_id"]
        # A nonzero exit or timeout cannot turn a committed batch into FAILED.
        finalised = _finalise_verified(
            batch_id, lease, config.lock, config, expected_starting_batch=starting_batch,
        )
        return {
            **finalised, "subprocess": outcome,
            "execution_enabled": False,
            "mode": "STAGE8_MOCK_LIFECYCLE" if runner is not None
                    else "STAGE8_VERIFIED_CLONE_RECOVERY",
        }
