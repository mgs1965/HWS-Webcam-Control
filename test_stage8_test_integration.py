"""Stage C lifecycle regressions using guarded, disposable fixtures only."""

import builtins
import importlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

import hws_stage8_test_fixtures as fixtures
import hws_stage8_test_safety as safety


def process_state():
    return (
        os.open, os.read, os.write, os.stat, os.lstat, os.fstat,
        os.getuid, os.geteuid, os.getgid, os.getegid,
        Path.stat, Path.lstat, builtins.__import__,
        sqlite3.connect, sqlite3.dbapi2.connect,
        tempfile.tempdir, sys.dont_write_bytecode, dict(os.environ),
    )


class LifecycleIsolationTests(unittest.TestCase):
    def run_injected_case(self, phase):
        baseline = process_state()
        scope = sys.modules[__name__]
        previous = {name: scope.__dict__.get(name) for name in ("ROOT", "sample")}
        present = {name for name in previous if hasattr(scope, name)}

        class Injected(fixtures.GuardedStage8TestCase):
            MODULES = {"sample": "sqlite_v3_recovery_stage8_config"}

            def setUp(inner):
                super().setUp()
                inner.connection = sqlite3.connect(inner.guard.root / "injected.db")
                inner.connection.execute("CREATE TABLE fixture(value)")
                os.environ["HWS_STAGE_C_DISPOSABLE"] = "fixture"
                if phase == "setup":
                    raise RuntimeError("Stage C injected setup failure")
                if phase == "cleanup":
                    inner.addCleanup(inner.fail_cleanup)

            def fail_cleanup(inner):
                raise OSError("Stage C injected cleanup callback failure")

            def runTest(inner):
                if phase == "body":
                    inner.fail("Stage C injected body failure")

        case = Injected()
        result = unittest.TestResult()
        case.run(result)
        if phase == "body":
            self.assertEqual(len(result.failures), 1)
            self.assertEqual(result.errors, [])
            diagnostic = result.failures[0][1]
        else:
            self.assertEqual(len(result.errors), 1)
            self.assertEqual(result.failures, [])
            diagnostic = result.errors[0][1]
        self.assertIn("Stage C injected " + phase, diagnostic)
        self.assertEqual(process_state(), baseline)
        self.assertIsNone(safety._ACTIVE)
        self.assertFalse(case.guard.root.exists())
        self.assertNotIn("recover_live_meteobridge_minutes_v2", sys.modules)
        with self.assertRaises(sqlite3.ProgrammingError):
            case.connection.execute("SELECT 1")
        for name in previous:
            self.assertEqual(hasattr(scope, name), name in present)
            if name in present:
                self.assertIs(getattr(scope, name), previous[name])

    def test_setup_failure_closes_connections_and_restores_state(self):
        self.run_injected_case("setup")

    def test_body_failure_closes_connections_and_restores_state(self):
        self.run_injected_case("body")

    def test_cleanup_callback_failure_does_not_skip_other_cleanup(self):
        self.run_injected_case("cleanup")

    def test_failed_guarded_import_restores_bootstrap_aliases(self):
        baseline = process_state()
        scope = sys.modules[__name__]
        before = dict(scope.__dict__)

        class FailedImport(fixtures.GuardedStage8TestCase):
            MODULES = {"sample": "stage_c_injected_import_failure"}

            def runTest(inner):
                inner.fail("Body must not run after failed import")

        original = fixtures.importlib.import_module

        def refusing_import(name, *args, **kwargs):
            if name == "stage_c_injected_import_failure":
                raise RuntimeError("Stage C injected bootstrap import failure")
            return original(name, *args, **kwargs)

        case = FailedImport()
        result = unittest.TestResult()
        with patch.object(fixtures.importlib, "import_module", refusing_import):
            case.run(result)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.failures, [])
        self.assertIn("Stage C injected bootstrap import failure", result.errors[0][1])
        self.assertEqual(process_state(), baseline)
        self.assertIsNone(safety._ACTIVE)
        self.assertFalse(case.guard.root.exists())
        self.assertNotIn("recover_live_meteobridge_minutes_v2", sys.modules)
        for name in ("ROOT", "sample"):
            self.assertEqual(name in scope.__dict__, name in before)
            if name in before:
                self.assertIs(scope.__dict__[name], before[name])

    def test_selected_real_cases_and_ordinary_io_between_both_orders(self):
        safety_tests = importlib.import_module("test_stage8_safety")
        preparation_tests = importlib.import_module("test_stage8_prepare_clone")
        cases = (
            (safety_tests.Stage8SafetyTests, "test_successful_mocked_lifecycle"),
            (preparation_tests.PrepareCloneTests, "test_fixture_override_rejects_nonisolated_parent"),
        )
        with tempfile.TemporaryDirectory(
            prefix="hws-stage8-stage-c-sentinel-", dir="/tmp",
        ) as directory:
            marker = Path(directory) / "ordinary.txt"
            for order in (cases, tuple(reversed(cases))):
                for cls, name in order:
                    baseline = process_state()
                    result = unittest.TestResult()
                    cls(name).run(result)
                    self.assertTrue(result.wasSuccessful(), result.errors or result.failures)
                    self.assertEqual(process_state(), baseline)
                    self.assertIsNone(safety._ACTIVE)
                    marker.write_bytes(b"ordinary unrelated test")
                    self.assertEqual(marker.read_bytes(), b"ordinary unrelated test")
                    marker.unlink()


class ConstantsIsolationTests(unittest.TestCase):
    def test_constants_view_does_not_execute_module_statements_or_calls(self):
        with safety.FixtureGuard() as guard:
            engine = guard.root / "recover_live_meteobridge_minutes_v2.py"
            engine.write_text(
                "raise RuntimeError('Stage C engine body must never run')\n"
                "SENSORS = [('temperature', 0, 'temperature', 0.001)]\n"
                "MAX_HISTORY_SECONDS = 30 * 86400\n"
                "MAX_WINDOW_SECONDS = 6 * 3600\n"
            )
            with fixtures.engine_constants(guard.root) as view:
                self.assertEqual(view.SENSORS[0][1], 0)
                self.assertFalse(hasattr(view, "main"))
            self.assertNotIn("recover_live_meteobridge_minutes_v2", sys.modules)
            marker = guard.root / "must-not-be-created"
            engine.write_text(
                f"SENSORS = __import__('pathlib').Path({str(marker)!r}).touch()\n"
                "MAX_HISTORY_SECONDS = 30 * 86400\n"
                "MAX_WINDOW_SECONDS = 6 * 3600\n"
            )
            with self.assertRaises(ValueError):
                with fixtures.engine_constants(guard.root):
                    self.fail("An executable constant expression must be rejected")
            self.assertFalse(marker.exists())
            self.assertNotIn("recover_live_meteobridge_minutes_v2", sys.modules)

    def test_preloaded_engine_dependency_is_rejected_without_replacement(self):
        name = "recover_live_meteobridge_minutes_v2"
        inert = ModuleType(name)
        with safety.FixtureGuard() as guard:
            with patch.dict(sys.modules, {name: inert}):
                with self.assertRaisesRegex(safety.IsolationViolation, "must not be preloaded"):
                    with fixtures.engine_constants(guard.root):
                        self.fail("A preloaded engine must not be accepted")
                self.assertIs(sys.modules[name], inert)
        self.assertNotIn(name, sys.modules)


class PortableObservationTests(unittest.TestCase):
    def test_non_1000_observations_preserve_valid_and_invalid_ownership(self):
        original_getters = (os.getuid, os.geteuid, os.getgid, os.getegid)
        with safety.FixtureGuard(
            read_roots=(Path(__file__).parent,),
        ) as guard:
            config = importlib.import_module("sqlite_v3_recovery_stage8_config")
            path = guard.root / "owned.db"
            path.touch(mode=0o600)
            native = safety._LSTAT(path)
            self.assertEqual(native.st_uid, safety._GETUID())
            observed_uid, observed_gid = 23456, 34567

            def observed(info, uid=observed_uid, gid=observed_gid):
                values = list(info)
                values[4:6] = uid, gid
                return os.stat_result(values)

            def observed_root(candidate):
                self.assertEqual(Path(candidate), guard.root)
                actual = safety._LSTAT(candidate)
                self.assertEqual(actual.st_uid, safety._GETUID())
                return observed(actual)

            with (
                patch.object(fixtures, "_GETUID", return_value=observed_uid),
                patch.object(fixtures, "_LSTAT", observed_root),
            ):
                identities = fixtures.FixtureIdentities(guard)
            self.assertEqual((identities.uid, identities.gid), (observed_uid, observed_gid))
            actual_observation = observed(native)
            mapped = identities.map_info(path, actual_observation, actual_observation)
            self.assertEqual((mapped.st_uid, mapped.st_gid), (1000, 1000))
            with patch.object(Path, "lstat", return_value=mapped):
                self.assertEqual(config._identity(path), (native.st_dev, native.st_ino))
            invalid = observed(native, uid=observed_uid + 1)
            rejected = identities.map_info(path, invalid, actual_observation)
            self.assertEqual(rejected.st_uid, observed_uid + 1)
            with patch.object(Path, "lstat", return_value=rejected):
                with self.assertRaisesRegex(RuntimeError, "ownership or permissions"):
                    config._identity(path)
            invalid_group = observed(native, gid=observed_gid + 1)
            self.assertEqual(
                identities.map_info(path, invalid_group, actual_observation).st_gid,
                observed_gid + 1,
            )
            self.assertEqual(
                (os.getuid, os.geteuid, os.getgid, os.getegid), original_getters,
            )
            self.assertEqual(safety._LSTAT(path).st_uid, native.st_uid)
