"""Focused regressions for Stage B's test-only bootstrap and identity views."""

import os
import sys
from unittest.mock import patch

from hws_stage8_test_fixtures import GuardedStage8TestCase
from hws_stage8_test_safety import IsolationViolation, _GETUID, _LSTAT


class FixtureBootstrapTests(GuardedStage8TestCase):
    MODULES = {
        "worker": "sqlite_v3_recovery_stage8_subprocess",
        "handoff": "sqlite_v3_recovery_stage8_guarded_handoff",
    }

    def test_owned_metadata_and_accounts_are_mapped_only_in_test_views(self):
        path = self.guard.root / "owned.txt"
        path.write_text("fixture")
        actual = _LSTAT(path)
        mapped = path.lstat()
        self.assertEqual((mapped.st_uid, mapped.st_gid), (1000, 1000))
        for field in ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns"):
            self.assertEqual(getattr(mapped, field), getattr(actual, field), field)
        self.assertEqual(os.getuid(), _GETUID())
        self.assertEqual(worker.os.getuid(), 1000)
        self.assertEqual(worker.os.getegid(), 1000)
        self.identities.root_artifacts.add(path)
        self.assertEqual((path.lstat().st_uid, path.lstat().st_gid), (0, 0))

    def test_wrong_owner_group_and_execution_account_remain_rejected(self):
        path = self.guard.root / "engine.lock"
        path.touch(mode=0o600)
        with patch.object(worker, "ENGINE_LOCK", path):
            worker.validate_engine_lock()
            real_fstat = os.fstat
            for position in (4, 5):
                def wrong_owner(fd):
                    values = list(real_fstat(fd))
                    values[position] += 20000
                    return os.stat_result(values)
                with patch.object(os, "fstat", wrong_owner):
                    with self.assertRaisesRegex(RuntimeError, "lock ownership"):
                        worker.validate_engine_lock()
        with patch.object(self.identities.os, "getuid", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "execution account"):
                handoff.validate_stage8_service_boundary()

    def test_engine_dependency_has_constants_but_no_executable_engine_api(self):
        view = sys.modules["recover_live_meteobridge_minutes_v2"]
        self.assertIs(view, self.engine_constants)
        self.assertEqual(
            set(view.__dict__) - {"__name__", "__doc__", "__package__", "__loader__", "__spec__"},
            {"SENSORS", "MAX_HISTORY_SECONDS", "MAX_WINDOW_SECONDS"},
        )
        with self.assertRaises(AttributeError):
            getattr(view, "main")
        self.assertTrue(all(not callable(value) for value in view.__dict__.values()))

    def test_actual_nonfixture_ownership_cannot_be_mapped(self):
        path = self.guard.root / "owned.txt"
        path.touch()
        actual = _LSTAT(path)
        values = list(actual)
        values[4] += 20000
        wrong_actual = os.stat_result(values)
        with self.assertRaisesRegex(IsolationViolation, "actual fixture ownership"):
            self.identities.map_info(path, actual, wrong_actual)

    def test_deleted_fixture_descriptor_preserves_identity_without_allowing_io(self):
        path = self.guard.root / "reserved.txt"
        path.touch()
        fd = os.open(path, os.O_RDONLY)
        try:
            actual = os.fstat(fd)
            path.unlink()
            mapped = worker.os.fstat(fd)
            self.assertEqual((mapped.st_dev, mapped.st_ino), (actual.st_dev, actual.st_ino))
            self.assertEqual(mapped.st_nlink, 0)
            with self.assertRaisesRegex(IsolationViolation, "Unowned descriptor"):
                os.read(fd, 1)
        finally:
            os.close(fd)
