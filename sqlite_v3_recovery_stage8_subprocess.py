#!/usr/bin/env python3
"""Stage 8 guarded recovery subprocess.

Real subprocess execution requires explicit activation, service authorisation
and a previously consumed single-use attempt claim.
"""

import hashlib
import os
import stat
import sys
from pathlib import Path

from sqlite_v3_recovery_stage8_config import (
    require_config, APPROVED_HOUR, APPROVED_SENSOR,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)
from sqlite_v3_recovery_stage8_registered import validate_registered_stage8

EXECUTION_ENABLED = False

ENGINE = Path(
    "/opt/hws-recovery/recover_live_meteobridge_minutes_v2.py"
)
ENGINE_LOCK = Path(
    "/mnt/weathercam/meteobridge-analysis/sqlite-v3-recovery.lock"
)

EXPECTED_HASH = (
    "c68c63d88d01ba75a62470b9ebf04478"
    "bc23828a68fed83787190aa85c6c328e"
)


def validate_engine_lock(expected_identity=None):
    """Require the existing shared engine lock; never create a replacement."""
    for path in (ENGINE_LOCK, *ENGINE_LOCK.parents):
        if path.is_symlink():
            raise RuntimeError("Symbolic-link engine lock path prohibited")
    parent = ENGINE_LOCK.parent.stat()
    if parent.st_uid != 1000 or parent.st_mode & 0o022:
        raise RuntimeError("Unsafe engine lock directory")
    fd = os.open(ENGINE_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError("Invalid engine lock file identity")
        if info.st_uid != 1000 or info.st_gid != 1000:
            raise RuntimeError("Invalid engine lock ownership")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("Invalid engine lock permissions")
        identity = info.st_dev, info.st_ino
        current = ENGINE_LOCK.lstat()
        if (current.st_dev, current.st_ino) != identity:
            raise RuntimeError("Engine lock identity changed during validation")
        if expected_identity is not None and identity != expected_identity:
            raise RuntimeError("Engine lock identity changed")
        return identity
    finally:
        os.close(fd)


def _validate_subprocess_identity(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validate exact clone identity, engine and command."""

    validate_lock_lease(lease, lock_path)
    config = require_config(config)
    if config.lock != lease.path:
        raise RuntimeError("Rehearsal lock mismatch")

    if (
        os.getuid() != 1000
        or os.geteuid() != 1000
        or os.getgid() != 1000
        or os.getegid() != 1000
    ):
        raise RuntimeError("Incorrect execution account")

    registered = validate_registered_stage8(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )
    weather, checkpoints = config.weather, config.checkpoints
    engine_lock_identity = validate_engine_lock()

    engine_info = ENGINE.lstat()

    if not stat.S_ISREG(engine_info.st_mode):
        raise RuntimeError("Invalid recovery engine")

    if engine_info.st_uid != 0 or engine_info.st_gid != 0:
        raise RuntimeError("Recovery engine ownership invalid")

    if stat.S_IMODE(engine_info.st_mode) & 0o022:
        raise RuntimeError("Recovery engine permissions invalid")

    actual_hash = hashlib.sha256(
        ENGINE.read_bytes()
    ).hexdigest()

    if actual_hash != EXPECTED_HASH:
        raise RuntimeError("Recovery engine fingerprint mismatch")

    command = [
        sys.executable,
        str(ENGINE),
        "--db", str(weather),
        "--start", str(APPROVED_HOUR),
        "--end", str(APPROVED_HOUR + 3540),
        "--only", APPROVED_SENSOR,
        "--commit",
        "--delay", "2",
    ]

    validate_registered_stage8(
        lease, lock_path, config,
        expected_starting_batch=registered["starting_batch"],
    )

    return {
        "command": command,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "engine_lock_identity": engine_lock_identity,
        "starting_batch": registered["starting_batch"],
        "execution_enabled": False,
        "mode": "STAGE8_SUBPROCESS_PREPARATION_ONLY",
    }


def execute_guarded_mock(
    lease, lock_path, runner=None, config=None, *, expected_starting_batch=None,
):
    """Exercise guarded handoff without launching a subprocess."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    prepared = prepare_subprocess(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )
    command = prepared["command"]

    validate_lock_lease(lease, lock_path)
    validate_registered_stage8(
        lease, lock_path, config,
        expected_starting_batch=prepared["starting_batch"],
    )

    outcome = runner(command)

    validate_lock_lease(lease, lock_path)

    if not isinstance(outcome, dict):
        raise ValueError("Invalid runner result")

    returncode = outcome.get("returncode")

    if type(returncode) is not int:
        raise ValueError("Invalid return code")

    return {
        "status": (
            "VERIFY_REQUIRED"
            if returncode == 0
            else "RECONCILIATION_REQUIRED"
        ),
        "returncode": returncode,
        "execution_enabled": False,
        "mode": "STAGE8_MOCK_ONLY",
    }


def run_guarded_subprocess(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Guarded Stage 8 clone recovery, disabled by default."""

    import subprocess

    from sqlite_v3_recovery_stage8_service_authorisation import (
        check_service_authorisation,
    )
    from sqlite_v3_recovery_stage7_guarded_execution import (
        protected_environment,
    )

    if not EXECUTION_ENABLED:
        raise RuntimeError("Real Stage 8 execution disabled")

    validate_lock_lease(lease, lock_path)

    config = require_config(config)
    check_service_authorisation(config)
    from sqlite_v3_recovery_stage8_lifecycle import require_claim

    with config.connect("checkpoints") as db:
        require_claim(db, config, expected_starting_batch=expected_starting_batch)

    prepared = prepare_subprocess_for_execution(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )

    command = prepared["command"]
    env = protected_environment()

    log_path = config.base / "stage8-recovery-execution.log"

    fd = os.open(
        log_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(fd, "wb") as log:
        validate_engine_lock(prepared["engine_lock_identity"])
        validate_registered_stage8(
            lease, lock_path, config,
            expected_starting_batch=prepared["starting_batch"],
        )
        try:
            process = subprocess.Popen(
                command,
                cwd=str(ENGINE.parent),
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            validate_lock_lease(lease, lock_path)
            return {
                "status": "RECONCILIATION_REQUIRED",
                "returncode": None,
                "timed_out": False,
                "launch_error": str(exc),
            }

        try:
            try:
                returncode = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                return {
                    "status": "RECONCILIATION_REQUIRED",
                    "returncode": None,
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
            try:
                cleanup_process_group(process)
            finally:
                try:
                    validate_engine_lock(prepared["engine_lock_identity"])
                finally:
                    validate_lock_lease(lease, lock_path)


def prepare_subprocess(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validation-only subprocess preparation."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    return _validate_subprocess_identity(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )


def prepare_subprocess_for_execution(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validate identity for an explicitly enabled execution."""

    if not EXECUTION_ENABLED:
        raise RuntimeError("Real Stage 8 execution disabled")

    return _validate_subprocess_identity(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )


def cleanup_process_group(process):
    """Terminate the subprocess group and reap its direct child."""

    import os
    import signal

    if not isinstance(process.pid, int) or process.pid <= 0:
        raise RuntimeError("Invalid subprocess PID")

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # The process group has already disappeared.
        pass

    # Reap the direct child even if it exited earlier.
    process.wait()

    return True
