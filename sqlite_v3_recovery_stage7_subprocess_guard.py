#!/usr/bin/env python3
"""Stage 7 subprocess termination guard.

Initial implementation for local test processes only.
No Meteobridge execution.
"""

import os
import signal
import subprocess
import sys

from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)

REAL_EXECUTION_ENABLED = False


def run_guarded(
    command,
    lease,
    lock_path,
    timeout=5,
):
    """Run a harmless local test subprocess under an active lock."""

    if REAL_EXECUTION_ENABLED:
        raise RuntimeError("Real recovery execution prohibited")

    validate_lock_lease(lease, lock_path)

    if not isinstance(command, (list, tuple)):
        raise ValueError("Invalid test command")

    if len(command) < 2:
        raise ValueError("Incomplete test command")

    # Restrict this implementation to Python test processes.
    if command[0] != sys.executable:
        raise RuntimeError("Only local Python tests permitted")

    if command[1] != "-c":
        raise RuntimeError("Only inline Python tests permitted")

    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("Invalid timeout")

    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    try:
        try:
            returncode = process.wait(timeout=timeout)

            return {
                "status": (
                    "VERIFY_REQUIRED"
                    if returncode == 0
                    else "RECONCILIATION_REQUIRED"
                ),
                "returncode": returncode,
                "timed_out": False,
            }

        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

            return {
                "status": "RECONCILIATION_REQUIRED",
                "returncode": process.returncode,
                "timed_out": True,
            }

    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

        validate_lock_lease(lease, lock_path)
