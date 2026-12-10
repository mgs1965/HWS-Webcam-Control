
#!/usr/bin/env python3
"""Stage 7 verified coordinator orchestration test."""

import sqlite3
from unittest.mock import patch

import sqlite_v3_recovery_stage7_guarded_execution as guard
import sqlite_v3_recovery_stage7_reconcile_coordinator as reconciliation
import sqlite_v3_recovery_stage7_worker_finalise as finalisation

from sqlite_v3_recovery_stage7_lock import execution_lock
from sqlite_v3_recovery_stage7_registered_execution import APPROVED_BASE


def main():
    print("===== STAGE 7 VERIFIED COORDINATOR TEST =====")

    lock = APPROVED_BASE / "execution.lock"
    calls = []

    class FakeCursor:
        def fetchall(self):
            return [(999999,)]

    class FakeDatabase:
        def execute(self, sql, params=()):
            assert "import_batch" in sql
            calls.append("batch_lookup")
            return FakeCursor()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    real_connect = sqlite3.connect

    def checked_connect(database, *args, **kwargs):
        if (
            "weather.db" in str(database)
            and "mode=ro" in str(database)
            and checked_connect.batch_lookup_enabled
        ):
            checked_connect.batch_lookup_enabled = False
            return FakeDatabase()

        return real_connect(database, *args, **kwargs)

    checked_connect.batch_lookup_enabled = False

    def checked_recovery(command, lease, lock_path):
        lease.require_active()
        calls.append("recovery")
        checked_connect.batch_lookup_enabled = True

        return {
            "status": "VERIFY_REQUIRED",
            "returncode": 0,
            "timed_out": False,
        }

    def checked_reconcile(weather, checkpoints, checkpoint_id):
        calls.append("reconcile")
        assert checkpoint_id == 1

        return "VERIFIED", "Test-only verified evidence"

    def checked_finalise(
        weather,
        checkpoints,
        checkpoint_id,
        attempt_id,
        batch_id,
        lease,
        lock_path,
    ):
        lease.require_active()

        assert checkpoint_id == 1
        assert attempt_id == 1
        assert batch_id == 999999

        calls.append("finalise")

        return {
            "status": "COMPLETE",
            "remaining": 0,
            "recovery_inserted": 1,
        }

    with patch.object(
        guard, "EXECUTION_ENABLED", True
    ), patch.object(
        guard,
        "run_real_subprocess",
        side_effect=checked_recovery,
    ), patch.object(
        sqlite3,
        "connect",
        side_effect=checked_connect,
    ), patch.object(
        reconciliation,
        "reconcile",
        side_effect=checked_reconcile,
    ), patch.object(
        finalisation,
        "finalise_with_lease",
        side_effect=checked_finalise,
    ):
        result = guard.execute_verified_lifecycle()

    assert result["status"] == "COMPLETE"
    assert result["remaining"] == 0
    assert result["recovery_inserted"] == 1

    assert calls == [
        "recovery",
        "batch_lookup",
        "reconcile",
        "finalise",
    ], calls

    assert guard.EXECUTION_ENABLED is False

    print("PASS: Recovery handoff")
    print("PASS: Recovery batch correlation")
    print("PASS: Reconciliation required")
    print("PASS: Finalisation under active lock")
    print("PASS: Correct lifecycle ordering")
    print("PASS: Execution flag restored")

    with execution_lock(lock):
        print("PASS: Lock released after completion")

    print("===== VERIFIED COORDINATOR TEST PASSED =====")
    print("No real recovery subprocess")
    print("No Meteobridge requests")
    print("No database changes")


if __name__ == "__main__":
    main()
