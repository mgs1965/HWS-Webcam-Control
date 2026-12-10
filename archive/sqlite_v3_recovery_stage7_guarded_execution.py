#!/usr/bin/env python3
"""Stage 7 guarded Davis clone execution.

Initial validation-only implementation.
No recovery subprocess or database writes.
"""

from pathlib import Path
from sqlite_v3_recovery_stage7_lock import execution_lock

from sqlite_v3_recovery_stage7_registered_execution import (
    validate_registered,
    APPROVED_BASE,
)

from sqlite_v3_recovery_stage7_real_clone_adapter import (
    APPROVED_HOUR,
    APPROVED_SENSOR,
)

# Root-owned, fingerprint-verified recovery engine.
APPROVED_ENGINE = Path(
    "/opt/hws-recovery/recover_live_meteobridge_minutes_v2.py"
)

EXECUTION_ENABLED = False


def prepare_guarded_execution():
    """Validate the existing registered Davis recovery attempt."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    weather = APPROVED_BASE / "weather.db"
    checkpoints = APPROVED_BASE / "checkpoints.db"
    lock = APPROVED_BASE / "execution.lock"

    with execution_lock(lock) as lease:

        registered = validate_registered(
            weather,
            checkpoints,
            checkpoint_id=1,
            attempt_id=1,
            lease=lease,
            lock_path=lock,
        )

        command = [
            "python3",
            str(APPROVED_ENGINE),
            "--db", str(weather),
            "--start", str(APPROVED_HOUR),
            "--end", str(APPROVED_HOUR + 3540),
            "--only", APPROVED_SENSOR,
            "--commit",
            "--delay", "2",
        ]

        if registered["execution_enabled"] is not False:
            raise RuntimeError("Unsafe registered attempt")

        if not APPROVED_ENGINE.is_file():
            raise RuntimeError("Recovery engine missing")

        if command[command.index("--db") + 1] != str(weather):
            raise RuntimeError("Recovery destination mismatch")

        if command[command.index("--only") + 1] != "th0temp":
            raise RuntimeError("Recovery sensor mismatch")

        lease.require_active()

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "starting_batch": registered["starting_batch"],
            "command": command,
            "timeout_seconds": 120,
            "execution_enabled": False,
            "mode": "GUARDED_EXECUTION_DISABLED",
        }


def protected_environment():
    """Use credentials supplied by the service environment."""

    import os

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

    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }

    for key in (
        "HWS_METEOBRIDGE_URL",
        "HWS_METEOBRIDGE_USER",
        "HWS_METEOBRIDGE_PASSWORD",
    ):
        if os.environ.get(key):
            env[key] = os.environ[key]

    return env


def run_registered_clone():
    """Validate registered clone execution under one lock.

    Real subprocess execution remains prohibited.
    """

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    weather = APPROVED_BASE / "weather.db"
    checkpoints = APPROVED_BASE / "checkpoints.db"
    lock = APPROVED_BASE / "execution.lock"

    with execution_lock(lock) as lease:
        registered = validate_registered(
            weather,
            checkpoints,
            checkpoint_id=1,
            attempt_id=1,
            lease=lease,
            lock_path=lock,
        )

        if registered["execution_enabled"] is not False:
            raise RuntimeError("Unsafe registered attempt")

        command = [
            "python3",
            str(APPROVED_ENGINE),
            "--db", str(weather),
            "--start", str(APPROVED_HOUR),
            "--end", str(APPROVED_HOUR + 3540),
            "--only", APPROVED_SENSOR,
            "--commit",
            "--delay", "2",
        ]

        if not APPROVED_ENGINE.is_file():
            raise RuntimeError("Recovery engine missing")

        if command[command.index("--db") + 1] != str(weather):
            raise RuntimeError("Recovery destination mismatch")

        if command[command.index("--only") + 1] != APPROVED_SENSOR:
            raise RuntimeError("Recovery sensor mismatch")

        lease.require_active()

        # No subprocess invocation is permitted here.
        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "starting_batch": registered["starting_batch"],
            "command": command,
            "execution_enabled": False,
            "mode": "REGISTERED_CLONE_EXECUTION_DISABLED",
        }


def execute_registered_clone(runner=None):
    """Execute a mocked recovery under one continuous Stage 7 lock.

    Real subprocess execution is prohibited.
    """

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    from sqlite_v3_recovery_stage7_clone_executor import (
        execute_clone,
    )

    weather = APPROVED_BASE / "weather.db"
    checkpoints = APPROVED_BASE / "checkpoints.db"
    lock = APPROVED_BASE / "execution.lock"

    with execution_lock(lock) as lease:
        registered = validate_registered(
            weather,
            checkpoints,
            checkpoint_id=1,
            attempt_id=1,
            lease=lease,
            lock_path=lock,
        )

        if registered["execution_enabled"] is not False:
            raise RuntimeError("Unsafe registered attempt")

        outcome = execute_clone(
            weather,
            checkpoints,
            APPROVED_SENSOR,
            APPROVED_HOUR,
            lease,
            lock,
            runner=runner,
        )

        lease.require_active()

        if outcome["real_execution"] is not False:
            raise RuntimeError("Unexpected real execution")

        if outcome["status"] not in (
            "VERIFY_REQUIRED",
            "RECONCILIATION_REQUIRED",
        ):
            raise RuntimeError("Invalid execution outcome")

        return {
            "checkpoint_id": 1,
            "attempt_id": 1,
            "starting_batch": registered["starting_batch"],
            "status": outcome["status"],
            "returncode": outcome["returncode"],
            "execution_enabled": False,
            "mode": "REGISTERED_CLONE_MOCKED_EXECUTION",
        }


def run_real_subprocess(command, lease, lock_path):
    """Guarded Meteobridge subprocess, disabled by default."""

    import os
    import signal
    import subprocess
    import sys

    from sqlite_v3_recovery_stage7_worker_finalise import (
        validate_lock_lease,
    )

    if not EXECUTION_ENABLED:
        raise RuntimeError(
            "Real Meteobridge execution remains disabled"
        )

    validate_lock_lease(lease, lock_path)

    weather = APPROVED_BASE / "weather.db"

    expected = [
        sys.executable,
        str(APPROVED_ENGINE),
        "--db", str(weather),
        "--start", str(APPROVED_HOUR),
        "--end", str(APPROVED_HOUR + 3540),
        "--only", APPROVED_SENSOR,
        "--commit",
        "--delay", "2",
    ]

    if command != expected:
        raise RuntimeError("Unapproved recovery command")

    # Independent root-controlled clone authorisation.
    # Changing EXECUTION_ENABLED alone is insufficient.
    from sqlite_v3_recovery_stage7_service_authorisation import (
        check_service_authorisation,
    )

    check_service_authorisation()

    # Verify the approved recovery engine before launch.
    import hashlib
    import stat

    expected_hash = (
        "c68c63d88d01ba75a62470b9ebf04478"
        "bc23828a68fed83787190aa85c6c328e"
    )

    engine_info = APPROVED_ENGINE.lstat()

    if not stat.S_ISREG(engine_info.st_mode):
        raise RuntimeError("Recovery engine is not a regular file")

    actual_hash = hashlib.sha256(
        APPROVED_ENGINE.read_bytes()
    ).hexdigest()

    if actual_hash != expected_hash:
        raise RuntimeError("Recovery engine fingerprint mismatch")

    # Validate disposable clone identities immediately before launch.
    import os

    from sqlite_v3_recovery_stage7_execution_coordinator import (
        PRODUCTION_WEATHER,
        PRODUCTION_CHECKPOINTS,
    )

    weather = APPROVED_BASE / "weather.db"
    checkpoints = APPROVED_BASE / "checkpoints.db"

    for candidate, expected_name in (
        (weather, "weather.db"),
        (checkpoints, "checkpoints.db"),
    ):
        info = candidate.lstat()

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Clone database is not a regular file")

        if info.st_uid != 1000:
            raise RuntimeError("Clone database ownership invalid")

        if candidate.parent.resolve() != APPROVED_BASE.resolve():
            raise RuntimeError("Clone directory mismatch")

        if candidate.name != expected_name:
            raise RuntimeError("Clone filename mismatch")

        for production in (
            PRODUCTION_WEATHER,
            PRODUCTION_CHECKPOINTS,
        ):
            if production.exists() and os.path.samefile(
                candidate, production
            ):
                raise RuntimeError("Production database prohibited")

    validate_lock_lease(lease, lock_path)

    env = protected_environment()

    # The systemd service must already run as mgs.
    # Never launch recovery with elevated privileges.
    if (
        os.getuid() != 1000
        or os.geteuid() != 1000
        or os.getgid() != 1000
        or os.getegid() != 1000
    ):
        raise RuntimeError("Stage 7 execution account invalid")

    privileged_command = command

    # Restricted log for the disposable clone rehearsal.
    log_path = APPROVED_BASE / "stage7-recovery-execution.log"

    log_fd = os.open(
        log_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )

    try:
        with os.fdopen(log_fd, "wb") as log:
            process = subprocess.Popen(
                privileged_command,
                cwd=str(APPROVED_ENGINE.parent),
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

            try:
                try:
                    returncode = process.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()

                    return {
                        "status": "RECONCILIATION_REQUIRED",
                        "returncode": process.returncode,
                        "timed_out": True,
                    }

                return {
                    "status": (
                        "VERIFY_REQUIRED"
                        if returncode == 0
                        else "RECONCILIATION_REQUIRED"
                    ),
                    "returncode": returncode,
                    "timed_out": False,
                }

            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()

                validate_lock_lease(lease, lock_path)
    except BaseException:
        raise


def execute_verified_lifecycle():
    """Controlled Davis clone recovery and verified finalisation.

    Disabled until explicit clone-execution authorisation.
    """

    if not EXECUTION_ENABLED:
        raise RuntimeError(
            "Verified clone execution remains disabled"
        )

    import sqlite3
    import sys

    from sqlite_v3_recovery_stage7_reconcile_coordinator import (
        reconcile,
    )
    from sqlite_v3_recovery_stage7_worker_finalise import (
        finalise_with_lease,
    )

    weather = APPROVED_BASE / "weather.db"
    checkpoints = APPROVED_BASE / "checkpoints.db"
    lock = APPROVED_BASE / "execution.lock"

    with execution_lock(lock) as lease:
        registered = validate_registered(
            weather,
            checkpoints,
            checkpoint_id=1,
            attempt_id=1,
            lease=lease,
            lock_path=lock,
        )

        command = [
            sys.executable,
            str(APPROVED_ENGINE),
            "--db", str(weather),
            "--start", str(APPROVED_HOUR),
            "--end", str(APPROVED_HOUR + 3540),
            "--only", APPROVED_SENSOR,
            "--commit",
            "--delay", "2",
        ]

        outcome = run_real_subprocess(
            command,
            lease,
            lock,
        )

        if outcome["status"] != "VERIFY_REQUIRED":
            raise RuntimeError(
                "Recovery requires reconciliation"
            )

        lease.require_active()

        with sqlite3.connect(
            f"{weather.resolve().as_uri()}?mode=ro",
            uri=True,
        ) as db:
            batches = db.execute("""
                SELECT b.id
                FROM import_batch b
                JOIN source_system s
                  ON s.id=b.source_system_id
                WHERE b.id>?
                  AND s.code='METEOBRIDGE_LIVE_RECOVERY'
                  AND b.source_path='meteobridge:database-ui:minute'
                  AND b.selection_start='2026-12-03T02:00:00Z'
                  AND b.selection_end='2026-12-03T02:59:00Z'
                  AND b.status='completed'
            """, (
                registered["starting_batch"],
            )).fetchall()

        if len(batches) != 1:
            raise RuntimeError(
                "Expected exactly one committed recovery batch"
            )

        batch_id = batches[0][0]

        decision, reason = reconcile(
            weather,
            checkpoints,
            1,
        )

        if decision != "VERIFIED":
            raise RuntimeError(
                "Recovery provenance not verified"
            )

        lease.require_active()

        finalised = finalise_with_lease(
            weather,
            checkpoints,
            1,
            1,
            batch_id,
            lease,
            lock,
        )

        lease.require_active()

        return {
            "batch_id": batch_id,
            "status": finalised["status"],
            "remaining": finalised["remaining"],
            "recovery_inserted": finalised["recovery_inserted"],
            "mode": "VERIFIED_CLONE_RECOVERY",
        }


def execute_single_use_clone():
    """Explicitly authorised, single-process clone execution."""

    import os

    from sqlite_v3_recovery_stage7_service_authorisation import (
        check_service_authorisation,
    )

    global EXECUTION_ENABLED

    if EXECUTION_ENABLED:
        raise RuntimeError("Execution already enabled")

    if (
        os.getuid() != 1000
        or os.geteuid() != 1000
        or os.getgid() != 1000
        or os.getegid() != 1000
    ):
        raise RuntimeError("Incorrect execution account")

    # Fail before enabling execution.
    check_service_authorisation()

    try:
        EXECUTION_ENABLED = True
        return execute_verified_lifecycle()
    finally:
        EXECUTION_ENABLED = False
