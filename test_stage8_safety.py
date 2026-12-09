#!/usr/bin/env python3
"""Fixture-only Stage 8 safety tests, discoverable by unittest and pytest."""

import errno
import hashlib
import io
import os
from pathlib import Path
import shlex
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch
from hws_stage8_test_fixtures import GuardedStage8TestCase


ROOT = None
class Stage8SafetyTests(GuardedStage8TestCase):
    MODULES = {
        "config_module": "sqlite_v3_recovery_stage8_config",
        "lifecycle": "sqlite_v3_recovery_stage8_lifecycle",
        "worker": "sqlite_v3_recovery_stage8_subprocess",
        "failure": "sqlite_v3_recovery_stage8_failure",
        "verification": "sqlite_v3_recovery_stage8_verification",
        "registered": "sqlite_v3_recovery_stage8_registered",
        "handoff": "sqlite_v3_recovery_stage8_guarded_handoff",
        "adapter": "sqlite_v3_recovery_stage8_clone_adapter",
        "coordinator": "sqlite_v3_recovery_stage8_coordinator",
        "service_auth": "sqlite_v3_recovery_stage8_service_authorisation",
        "root_auth": "sqlite_v3_recovery_stage8_authorisation",
        "service_entry": "sqlite_v3_recovery_stage8_service",
        "deployment": "sqlite_v3_recovery_stage8_deployment",
        "finaliser": "sqlite_v3_recovery_production_finalise",
        "guarded": "sqlite_v3_recovery_stage7_guarded_execution",
        "stage7_paths": "sqlite_v3_recovery_stage7_execution_coordinator",
        "lock_module": "sqlite_v3_recovery_stage7_lock",
    }

    def setUp(self):
        super().setUp()
        scope = sys.modules[__name__]
        for name, value in (
            ("HOUR", config_module.APPROVED_HOUR),
            ("MISSING", config_module.APPROVED_HOUR + 24 * 60),
            ("execution_lock", lock_module.execution_lock),
        ):
            self.stack.enter_context(patch.object(scope, name, value, create=True))
        self.starting_batch = 8337
        self.base = Path(tempfile.mkdtemp(prefix="clone-", dir=ROOT))
        self.weather = self.base / "weather.db"
        self.checkpoints = self.base / "checkpoints.db"
        with sqlite3.connect(self.weather) as db:
            db.executescript("""
                CREATE TABLE source_system(id INTEGER PRIMARY KEY,code TEXT);
                CREATE TABLE import_batch(
                    id INTEGER PRIMARY KEY,source_system_id INTEGER,
                    source_path TEXT,selection_start TEXT,selection_end TEXT,
                    status TEXT,rows_inserted INTEGER
                );
                CREATE TABLE sensor(id INTEGER PRIMARY KEY,station_id INTEGER,code TEXT);
                CREATE TABLE sensor_observation(
                    sensor_id INTEGER,timestamp_utc INTEGER,
                    source_resolution_minutes INTEGER,import_batch_id INTEGER,
                    PRIMARY KEY(sensor_id,timestamp_utc,source_resolution_minutes)
                );
                INSERT INTO source_system VALUES(1,'METEOBRIDGE_LIVE');
                INSERT INTO source_system VALUES(2,'METEOBRIDGE_LIVE_RECOVERY');
                INSERT INTO import_batch VALUES(8337,1,'collector','','','completed',59);
                INSERT INTO sensor VALUES(7,0,'th0temp');
            """)
            db.executemany(
                "INSERT INTO sensor_observation VALUES(?,?,1,8337)",
                [(7, ts) for ts in range(HOUR, HOUR + 3600, 60) if ts != MISSING],
            )
        with sqlite3.connect(self.checkpoints) as db:
            db.executescript("""
                CREATE TABLE recovery_checkpoint(
                    id INTEGER PRIMARY KEY,station_id INTEGER,sensor_code TEXT,
                    hour_utc INTEGER,status TEXT,remaining_missing INTEGER,
                    attempt_count INTEGER,terminal_failure INTEGER,
                    next_retry_at TEXT,last_error TEXT,updated_at TEXT,
                    inserted_total INTEGER DEFAULT 0
                );
                CREATE TABLE recovery_attempt(
                    id INTEGER PRIMARY KEY,checkpoint_id INTEGER,status TEXT,
                    attempt_number INTEGER,starting_batch_id INTEGER,
                    recovery_batch_id INTEGER,completed_at TEXT,last_error TEXT,
                    verified_inserted INTEGER,remaining_missing INTEGER
                );
                CREATE TABLE recovery_attempt_missing_snapshot(
                    attempt_id INTEGER,sensor_id INTEGER,timestamp_utc INTEGER,
                    starting_collector_batch_id INTEGER
                );
                INSERT INTO recovery_attempt
                    VALUES(1,1,'STARTED',1,8337,NULL,NULL,NULL,NULL,NULL);
            """)
            db.execute("""
                INSERT INTO recovery_checkpoint
                    (id,station_id,sensor_code,hour_utc,status,remaining_missing,
                     attempt_count,terminal_failure)
                VALUES(1,0,'th0temp',?,'RUNNING',1,1,0)
            """, (HOUR,))
            db.execute(
                "INSERT INTO recovery_attempt_missing_snapshot VALUES(1,7,?,8337)",
                (MISSING,),
            )
        self.config = config_module.RehearsalConfig(
            self.base, "ea234f14-c9c8-4f4d-8db6-d5e8b3cf49ad",
        )
        self.engine = self.base / "mock-engine.py"
        self.engine.write_bytes(b"# Fixture engine; never executed.\n")
        self.engine_lock = self.base / "engine.lock"
        self.engine_lock.touch(mode=0o600)
        self.stack.enter_context(patch.object(worker, "ENGINE", self.engine))
        self.stack.enter_context(patch.object(worker, "ENGINE_LOCK", self.engine_lock))
        self.stack.enter_context(patch.object(
            worker, "EXPECTED_HASH", hashlib.sha256(self.engine.read_bytes()).hexdigest(),
        ))
        self.identities.root_artifacts.add(self.engine)

    def commit_recovery(self):
        recovery_batch = self.starting_batch + 1
        with sqlite3.connect(self.weather) as db:
            db.execute("""
                INSERT INTO import_batch VALUES(
                    ?,2,'meteobridge:database-ui:minute',
                    '2026-12-03T03:00:00Z','2026-12-03T03:59:00Z','completed',1
                )
            """, (recovery_batch,))
            db.execute(
                "INSERT INTO sensor_observation VALUES(?,?,1,?)",
                (7, MISSING, recovery_batch),
            )

    def set_registered_boundary(self, starting_batch):
        with sqlite3.connect(self.weather) as db:
            db.execute(
                "UPDATE import_batch SET id=? WHERE id=?",
                (starting_batch, self.starting_batch),
            )
            db.execute(
                "UPDATE sensor_observation SET import_batch_id=? WHERE import_batch_id=?",
                (starting_batch, self.starting_batch),
            )
        with sqlite3.connect(self.checkpoints) as db:
            db.execute("UPDATE recovery_attempt SET starting_batch_id=?", (starting_batch,))
            db.execute(
                "UPDATE recovery_attempt_missing_snapshot SET starting_collector_batch_id=?",
                (starting_batch,),
            )
        self.starting_batch = starting_batch

    def add_unexpected_batch(self):
        with sqlite3.connect(self.weather) as db:
            db.execute(
                "INSERT INTO import_batch VALUES(?,1,'collector','','','completed',0)",
                (self.starting_batch + 1,),
            )

    def run_lifecycle(self, runner):
        return lifecycle.execute_mock_lifecycle(runner, self.config)

    def successful_runner(self, command):
        self.assertEqual(command[command.index("--db") + 1], str(self.weather))
        self.assertEqual(command[command.index("--start") + 1], str(HOUR))
        self.assertEqual(command[command.index("--end") + 1], str(HOUR + 3540))
        self.assertEqual(command[command.index("--only") + 1], "th0temp")
        self.commit_recovery()
        return {"returncode": 0}

    def state(self):
        with sqlite3.connect(self.checkpoints) as db:
            checkpoint = db.execute("""
                SELECT status,remaining_missing,inserted_total
                FROM recovery_checkpoint WHERE id=1
            """).fetchone()
            attempt = db.execute("""
                SELECT status,recovery_batch_id FROM recovery_attempt WHERE id=1
            """).fetchone()
            exists = db.execute("""
                SELECT 1 FROM sqlite_master WHERE name='stage8_execution_claim'
            """).fetchone()
            claim = db.execute("SELECT state FROM stage8_execution_claim").fetchall() if exists else []
        return checkpoint, attempt, claim

    def assert_unfinalised(self):
        self.assertEqual(self.state()[:2], (("RUNNING", 1, 0), ("STARTED", None)))

    def test_successful_mocked_lifecycle(self):
        result = self.run_lifecycle(self.successful_runner)
        self.assertEqual((result["status"], result["remaining"]), ("COMPLETE", 0))
        self.assertEqual(self.state(), (("COMPLETE", 0, 1), ("COMPLETE", 8338), [("COMPLETE",)]))

    def test_newer_registered_boundary_full_lifecycle_and_replay_rejection(self):
        self.set_registered_boundary(12400)
        prepared = lifecycle.prepare_lifecycle(self.config)
        self.assertEqual(prepared["starting_batch"], 12400)
        with patch.object(handoff, "ENGINE", self.engine):
            self.assertEqual(
                handoff.prepare_registered_handoff(self.config)["starting_batch"], 12400,
            )
        self.assertEqual(failure.validate_failed_attempt(self.config)["starting_batch"], 12400)
        result = self.run_lifecycle(self.successful_runner)
        self.assertEqual((result["status"], result["batch_id"]), ("COMPLETE", 12401))
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(
                db.execute("SELECT starting_batch_id FROM recovery_attempt WHERE id=1").fetchone(),
                (12400,),
            )
            self.assertEqual(
                db.execute("SELECT starting_batch_id,state FROM stage8_execution_claim").fetchall(),
                [(12400, "COMPLETE")],
            )
        runner = Mock()
        with self.assertRaises(RuntimeError):
            self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assert_flags_reset()

    def test_positive_boundary_below_historical_fixture(self):
        self.set_registered_boundary(100)
        result = self.run_lifecycle(self.successful_runner)
        self.assertEqual((result["status"], result["batch_id"]), ("COMPLETE", 101))

    def test_newer_boundary_no_batch_failure(self):
        self.set_registered_boundary(12400)
        result = self.run_lifecycle(lambda command: {"returncode": 1})
        self.assertEqual(result["status"], "FAILED")
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(
                db.execute("SELECT starting_batch_id,state FROM stage8_execution_claim").fetchall(),
                [(12400, "FAILED")],
            )

    def change_batch_history(self, *, missing):
        with sqlite3.connect(self.weather) as db:
            if missing:
                db.execute("DELETE FROM import_batch")
            else:
                db.execute(
                    "UPDATE import_batch SET id=? WHERE id=?",
                    (self.starting_batch - 1, self.starting_batch),
                )

    def assert_batch_history_rejected(self, *, missing):
        self.set_registered_boundary(100 if missing else 12400)
        self.change_batch_history(missing=missing)
        with execution_lock(self.config.lock) as lease:
            with self.assertRaisesRegex(RuntimeError, "batch history.*review"):
                verification.reconcile_stage8(self.config, lease, self.config.lock)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [])
        self.assert_flags_reset()

    def test_batch_history_missing_requires_review(self):
        self.assert_batch_history_rejected(missing=True)

    def test_batch_history_regressed_requires_review(self):
        self.assert_batch_history_rejected(missing=False)

    def assert_batch_history_lifecycle_rejected(self, *, missing, before_failure):
        self.set_registered_boundary(100 if missing else 12400)
        original = failure._transition_failed

        def transition(*args, **kwargs):
            self.change_batch_history(missing=missing)
            return original(*args, **kwargs)

        def stopped_worker(command):
            if not before_failure:
                self.change_batch_history(missing=missing)
            return {"returncode": 1}

        runner = Mock(side_effect=stopped_worker)
        if before_failure:
            transitioned = self.stack.enter_context(patch.object(
                failure, "_transition_failed", side_effect=transition,
            ))
        with self.assertRaisesRegex(RuntimeError, "batch history.*review"):
            self.run_lifecycle(runner)
        runner.assert_called_once()
        if before_failure:
            transitioned.assert_called_once()
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])
        self.assert_flags_reset()

    def test_batch_history_missing_after_worker_stays_unresolved(self):
        self.assert_batch_history_lifecycle_rejected(missing=True, before_failure=False)

    def test_batch_history_regressed_after_worker_stays_unresolved(self):
        self.assert_batch_history_lifecycle_rejected(missing=False, before_failure=False)

    def test_batch_history_missing_before_failure_transaction_stays_unresolved(self):
        self.assert_batch_history_lifecycle_rejected(missing=True, before_failure=True)

    def test_batch_history_regressed_before_failure_transaction_stays_unresolved(self):
        self.assert_batch_history_lifecycle_rejected(missing=False, before_failure=True)

    def test_batch_history_queries_share_one_read_snapshot(self):
        with sqlite3.connect(self.weather) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        self.add_unexpected_batch()
        original = type(self.config).connect
        removed = []
        readers = []

        @contextmanager
        def connect(config, kind, *, writable=False):
            with original(config, kind, writable=writable) as db:
                if kind != "weather" or writable:
                    yield db
                    return
                readers.append(db)

                class WeatherReader:
                    def execute(inner, sql, *parameters):
                        if sql.startswith("SELECT id FROM import_batch WHERE id>") and not removed:
                            with sqlite3.connect(self.weather) as writer:
                                writer.execute(
                                    "DELETE FROM import_batch WHERE id=?",
                                    (self.starting_batch + 1,),
                                )
                            removed.append(self.starting_batch + 1)
                        return db.execute(sql, *parameters)

                yield WeatherReader()

        with execution_lock(self.config.lock) as lease:
            with patch.object(type(self.config), "connect", connect):
                result = verification.reconcile_stage8(self.config, lease, self.config.lock)
        self.assertEqual(removed, [self.starting_batch + 1])
        self.assertEqual(result, {"decision": "BATCH", "batch_id": self.starting_batch + 1})
        self.assertFalse(any(db.in_transaction for db in readers))
        self.assert_unfinalised()

    def test_invalid_registered_boundaries_rejected(self):
        for boundary in (None, 0, -1, 8337.5, "invalid", b"8337"):
            with self.subTest(boundary=boundary):
                with sqlite3.connect(self.checkpoints) as db:
                    db.execute("UPDATE recovery_attempt SET starting_batch_id=?", (boundary,))
                runner = Mock()
                with self.assertRaisesRegex(RuntimeError, "positive integer"):
                    self.run_lifecycle(runner)
                runner.assert_not_called()
                self.assertEqual(self.state()[2], [])
        self.assert_flags_reset()

    def test_mismatched_registered_boundary_rejected(self):
        self.set_registered_boundary(12400)
        with sqlite3.connect(self.checkpoints) as db:
            db.execute("UPDATE recovery_attempt SET starting_batch_id=12399")
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "Recovery batch boundary changed"):
            self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assertEqual(self.state()[2], [])

    def test_import_batch_change_before_claim_rejected(self):
        original = lifecycle.prepare_subprocess

        def prepare(*args, **kwargs):
            result = original(*args, **kwargs)
            self.add_unexpected_batch()
            return result

        runner = Mock()
        with patch.object(lifecycle, "prepare_subprocess", side_effect=prepare):
            with self.assertRaisesRegex(RuntimeError, "Recovery batch boundary changed"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assertEqual(self.state()[2], [])

    def test_registered_boundary_change_before_claim_rejected(self):
        original = lifecycle.prepare_subprocess

        def prepare(*args, **kwargs):
            result = original(*args, **kwargs)
            self.set_registered_boundary(12400)
            return result

        runner = Mock()
        with patch.object(lifecycle, "prepare_subprocess", side_effect=prepare):
            with self.assertRaisesRegex(RuntimeError, "starting batch changed during attempt"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assertEqual(self.state()[2], [])

    def test_import_batch_change_after_claim_prevents_mock_execution(self):
        original = worker.execute_guarded_mock

        def execute(*args, **kwargs):
            self.add_unexpected_batch()
            return original(*args, **kwargs)

        runner = Mock()
        with patch.object(worker, "execute_guarded_mock", side_effect=execute):
            with self.assertRaisesRegex(RuntimeError, "Recovery batch boundary changed"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_durable_boundary_pin_rejects_changes_after_claim(self):
        original = worker.execute_guarded_mock

        def execute(*args, **kwargs):
            self.set_registered_boundary(12400)
            return original(*args, **kwargs)

        runner = Mock()
        with patch.object(worker, "execute_guarded_mock", side_effect=execute):
            with self.assertRaisesRegex(RuntimeError, "starting batch changed after execution claim"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assert_unfinalised()
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(
                db.execute("SELECT starting_batch_id,state FROM stage8_execution_claim").fetchall(),
                [(8337, "CLAIMED")],
            )

    def test_batch_change_during_pre_spawn_preparation_rejected(self):
        def environment():
            self.add_unexpected_batch()
            return {}

        with execution_lock(self.config.lock) as lease:
            lifecycle.claim_authorisation(self.config, lease)
            with patch.object(worker, "EXECUTION_ENABLED", True):
                with patch.object(service_auth, "check_service_authorisation", return_value=True):
                    with patch.object(guarded, "protected_environment", side_effect=environment):
                        with patch("subprocess.Popen") as popen:
                            with self.assertRaisesRegex(RuntimeError, "Recovery batch boundary changed"):
                                worker.run_guarded_subprocess(lease, self.config.lock, self.config)
        popen.assert_not_called()
        self.assert_unfinalised()
        self.assert_flags_reset()

    def replace_attempt_and_claim_boundary(self, starting_batch):
        self.set_registered_boundary(starting_batch)
        with sqlite3.connect(self.checkpoints) as db:
            db.execute(
                "UPDATE stage8_execution_claim SET starting_batch_id=?",
                (starting_batch,),
            )

    def test_initial_boundary_survives_attempt_and_claim_changes_before_execution(self):
        original = worker.execute_guarded_mock

        def execute(*args, **kwargs):
            self.replace_attempt_and_claim_boundary(100)
            return original(*args, **kwargs)

        runner = Mock()
        with patch.object(worker, "execute_guarded_mock", side_effect=execute):
            with self.assertRaisesRegex(RuntimeError, "starting batch changed during attempt"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assert_unfinalised()

    def test_initial_boundary_rechecked_inside_finalisation_transaction(self):
        original = lifecycle._finalise_verified

        def finalise(*args, **kwargs):
            self.replace_attempt_and_claim_boundary(100)
            return original(*args, **kwargs)

        with patch.object(lifecycle, "_finalise_verified", side_effect=finalise):
            with self.assertRaisesRegex(RuntimeError, "starting batch changed during attempt"):
                self.run_lifecycle(self.successful_runner)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_initial_boundary_rechecked_inside_failure_transaction(self):
        original = failure._transition_failed

        def transition(*args, **kwargs):
            self.replace_attempt_and_claim_boundary(100)
            return original(*args, **kwargs)

        with patch.object(failure, "_transition_failed", side_effect=transition):
            with self.assertRaisesRegex(RuntimeError, "starting batch changed during attempt"):
                self.run_lifecycle(lambda command: {"returncode": 1})
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_boundary_change_after_worker_leaves_attempt_unresolved(self):
        def runner(command):
            self.set_registered_boundary(12400)
            return {"returncode": 1}

        with self.assertRaisesRegex(RuntimeError, "starting batch changed after execution claim"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_recovery_verification_strictly_after_dynamic_boundary(self):
        self.set_registered_boundary(12400)
        self.commit_recovery()
        with execution_lock(self.config.lock) as lease:
            for batch_id in (12400, 12399):
                with self.subTest(batch_id=batch_id):
                    with self.assertRaisesRegex(ValueError, "Invalid recovery batch ID"):
                        verification.verify_stage8(self.config, batch_id, lease, self.config.lock)
            self.assertEqual(
                lifecycle.identify_recovery_batch(self.config, lease, self.config.lock), 12401,
            )
        verified = verification.prepare_verification(12401, self.config)
        self.assertEqual(verified["decision"].status, "COMPLETE")
        self.assert_unfinalised()

    def test_ambiguous_batches_after_newer_boundary_rejected(self):
        self.set_registered_boundary(12400)

        def runner(command):
            self.commit_recovery()
            with sqlite3.connect(self.weather) as db:
                db.execute("""
                    INSERT INTO import_batch
                    SELECT 12402,source_system_id,source_path,selection_start,
                           selection_end,status,0 FROM import_batch WHERE id=12401
                """)
            return {"returncode": 0}

        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def test_incorrect_provenance_after_newer_boundary_rejected(self):
        self.set_registered_boundary(12400)

        def runner(command):
            self.commit_recovery()
            with sqlite3.connect(self.weather) as db:
                db.execute("UPDATE import_batch SET selection_start='wrong' WHERE id=12401")
            return {"returncode": 0}

        with self.assertRaisesRegex(RuntimeError, "provenance mismatch"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def test_unpinned_legacy_claim_is_not_migrated_or_replayed(self):
        with sqlite3.connect(self.checkpoints) as db:
            db.executescript("""
                CREATE TABLE stage8_execution_claim(
                    authorisation_id TEXT PRIMARY KEY,attempt_id INTEGER UNIQUE,
                    rehearsal_base TEXT,state TEXT
                );
            """)
            db.execute(
                "INSERT INTO stage8_execution_claim VALUES (?,1,?,'CLAIMED')",
                (self.config.authorisation_id, str(self.base)),
            )
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "Unpinned legacy Stage 8 claim"):
            self.run_lifecycle(runner)
        runner.assert_not_called()
        with sqlite3.connect(self.checkpoints) as db:
            self.assertNotIn(
                "starting_batch_id",
                {row[1] for row in db.execute("PRAGMA table_info(stage8_execution_claim)")},
            )
        self.assert_unfinalised()

    def test_failed_subprocess_no_batch(self):
        result = self.run_lifecycle(lambda command: {"returncode": 1})
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(self.state(), (("FAILED", 1, 0), ("FAILED", None), [("FAILED",)]))

    def test_failed_subprocess_committed_batch(self):
        def runner(command):
            self.commit_recovery()
            return {"returncode": 1}
        result = self.run_lifecycle(runner)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["subprocess"]["returncode"], 1)

    def test_timeout_without_batch(self):
        def runner(command):
            raise subprocess.TimeoutExpired(command, 120)
        result = self.run_lifecycle(runner)
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(result["subprocess"]["timed_out"])

    def test_timeout_with_committed_batch(self):
        def runner(command):
            self.commit_recovery()
            raise subprocess.TimeoutExpired(command, 120)
        result = self.run_lifecycle(runner)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertTrue(result["subprocess"]["timed_out"])

    def test_process_launch_failure(self):
        def runner(command):
            raise OSError(errno.ENOENT, "Mock launch failure")
        result = self.run_lifecycle(runner)
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("Mock launch failure", result["subprocess"]["launch_error"])

    def test_duplicate_execution_after_interruption(self):
        def runner(command):
            raise RuntimeError("Mock interruption after durable claim")
        with self.assertRaisesRegex(RuntimeError, "Mock interruption"):
            self.run_lifecycle(runner)
        second = Mock()
        with self.assertRaisesRegex(RuntimeError, "replay or duplicate"):
            self.run_lifecycle(second)
        second.assert_not_called()
        self.assert_unfinalised()

    def test_completed_authorisation_replay(self):
        self.run_lifecycle(self.successful_runner)
        with execution_lock(self.config.lock) as lease:
            with self.assertRaisesRegex(RuntimeError, "replay or duplicate"):
                lifecycle.claim_authorisation(self.config, lease)
        second = Mock()
        with self.assertRaises(RuntimeError):
            self.run_lifecycle(second)
        second.assert_not_called()
        self.assertEqual(self.state()[2], [("COMPLETE",)])

    def test_new_authorisation_cannot_reexecute_same_attempt(self):
        with execution_lock(self.config.lock) as lease:
            lifecycle.claim_authorisation(self.config, lease)
        other = config_module.RehearsalConfig(
            self.base, "f0d09125-d0b1-42b9-ad65-68ea2e09a714",
        )
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "replay or duplicate"):
            lifecycle.execute_mock_lifecycle(runner, other)
        runner.assert_not_called()

    def test_overlapping_execution_rejected(self):
        runner = Mock()
        with execution_lock(self.config.lock):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                self.run_lifecycle(runner)
        runner.assert_not_called()

    def replace_clone_lock(self, path):
        path.rename(path.with_name(path.name + ".retired"))
        path.touch(mode=0o600)

    def test_clone_lock_existing_hardlink_rejected(self):
        self.config.lock.touch(mode=0o600)
        os.link(self.config.lock, self.base / "clone-lock-alias")
        with self.assertRaisesRegex(RuntimeError, "lock"):
            with execution_lock(self.config.lock):
                self.fail("Hard-linked clone lock accepted")

    def test_clone_lock_added_hardlink_invalidates_lease(self):
        with execution_lock(self.config.lock) as lease:
            os.link(self.config.lock, self.base / "clone-lock-alias")
            with self.assertRaisesRegex(RuntimeError, "lock"):
                lease.require_active()

    def test_clone_lock_path_changes_invalidate_lease(self):
        for change in ("deleted", "renamed", "replaced", "symlinked"):
            with self.subTest(change=change):
                path = self.base / (change + ".lock")
                with execution_lock(path) as lease:
                    if change == "deleted":
                        path.unlink()
                    elif change == "renamed":
                        path.rename(self.base / "renamed-old.lock")
                    elif change == "replaced":
                        self.replace_clone_lock(path)
                    else:
                        target = self.base / "symlink-target.lock"
                        path.rename(target)
                        path.symlink_to(target)
                    with self.assertRaisesRegex(RuntimeError, "lock"):
                        lease.require_active()

    def test_clone_lock_final_symlink_rejected_at_acquisition(self):
        target = self.base / "symlink-target.lock"
        target.write_bytes(b"untouched")
        target.chmod(0o600)
        self.config.lock.symlink_to(target)
        with self.assertRaises((RuntimeError, OSError)):
            with execution_lock(self.config.lock):
                self.fail("Symlinked clone lock accepted")
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_clone_lock_fifo_rejected_without_blocking_open(self):
        os.mkfifo(self.config.lock, 0o600)
        original = lock_module.os.open

        def nonblocking_open(path, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_NONBLOCK, "Potentially blocking FIFO open")
            return original(path, flags, *args, **kwargs)

        with patch.object(lock_module.os, "open", side_effect=nonblocking_open):
            with self.assertRaises((RuntimeError, OSError)):
                with execution_lock(self.config.lock):
                    self.fail("FIFO accepted as clone lock")

    def test_clone_lock_replacement_during_acquisition_rejected(self):
        for boundary in ("open", "flock"):
            with self.subTest(boundary=boundary):
                path = self.base / (boundary + ".lock")
                original_open = lock_module.os.open
                original_flock = lock_module.fcntl.flock

                def opening(*args, **kwargs):
                    fd = original_open(*args, **kwargs)
                    self.replace_clone_lock(path)
                    return fd

                def locking(*args, **kwargs):
                    result = original_flock(*args, **kwargs)
                    self.replace_clone_lock(path)
                    return result

                owner = lock_module.os if boundary == "open" else lock_module.fcntl
                name = "open" if boundary == "open" else "flock"
                with patch.object(owner, name, side_effect=opening if boundary == "open" else locking):
                    with self.assertRaisesRegex(RuntimeError, "lock"):
                        with execution_lock(path):
                            self.fail("Replaced clone lock accepted")

    def test_clone_lock_metadata_drift_invalidates_lease(self):
        with execution_lock(self.config.lock) as lease:
            for mode in (0o660, 0o601):
                with self.subTest(mode=mode):
                    self.config.lock.chmod(mode)
                    with self.assertRaisesRegex(RuntimeError, "lock"):
                        lease.require_active()
                    self.config.lock.chmod(0o600)

    def test_clone_lock_owner_drift_invalidates_both_observations(self):
        original_fstat = lock_module.os.fstat
        original_lstat = Path.lstat

        def wrong_owner(info):
            values = list(info)
            values[4] = info.st_uid + 1
            return os.stat_result(values)

        for observation in ("descriptor", "pathname"):
            with self.subTest(observation=observation):
                with execution_lock(self.config.lock) as lease:
                    def fstat(fd):
                        info = original_fstat(fd)
                        return wrong_owner(info) if fd == lease._fd else info

                    def lstat(path):
                        info = original_lstat(path)
                        return wrong_owner(info) if path == self.config.lock else info

                    owner = lock_module.os if observation == "descriptor" else Path
                    name = "fstat" if observation == "descriptor" else "lstat"
                    with patch.object(owner, name, fstat if observation == "descriptor" else lstat):
                        with self.assertRaisesRegex(RuntimeError, "lock"):
                            lease.require_active()

    def test_clone_lock_original_identity_remains_pinned(self):
        original_fstat = lock_module.os.fstat
        original_lstat = Path.lstat

        def different_identity(info, field):
            values = list(info)
            values[field] += 1
            return os.stat_result(values)

        with execution_lock(self.config.lock) as lease:
            for field in (1, 2):
                with self.subTest(field=field):
                    def fstat(fd):
                        info = original_fstat(fd)
                        return different_identity(info, field) if fd == lease._fd else info

                    def lstat(path):
                        info = original_lstat(path)
                        return different_identity(info, field) if path == self.config.lock else info

                    with patch.object(lock_module.os, "fstat", fstat), patch.object(Path, "lstat", lstat):
                        with self.assertRaisesRegex(RuntimeError, "lock"):
                            lease.require_active()

    def test_clone_lock_owner_permission_bits_remain_allowed(self):
        with execution_lock(self.config.lock) as lease:
            for mode in (0o700, 0o400, 0o200, 0o000, 0o600):
                self.config.lock.chmod(mode)
                lease.require_active()

    def test_clone_lock_independent_opens_preserve_exclusion(self):
        with execution_lock(self.config.lock) as lease:
            with self.assertRaisesRegex(RuntimeError, "already active"):
                with execution_lock(self.config.lock):
                    self.fail("Concurrent independent lock accepted")
            lease.require_active()
        with execution_lock(self.config.lock) as lease:
            lease.require_active()

    def test_clone_lock_invalid_descriptor_rejected(self):
        with execution_lock(self.config.lock) as lease:
            with patch.object(lock_module.os, "fstat", side_effect=OSError(errno.EBADF, "fixture")):
                with self.assertRaisesRegex(RuntimeError, "lock"):
                    lease.require_active()

    def test_clone_lock_exit_invalidates_and_closes_descriptor(self):
        for exceptional in (False, True):
            with self.subTest(exceptional=exceptional):
                try:
                    with execution_lock(self.config.lock) as lease:
                        fd = lease._fd
                        if exceptional:
                            raise ValueError("fixture interruption")
                except ValueError as exc:
                    self.assertTrue(exceptional)
                    self.assertEqual(str(exc), "fixture interruption")
                with self.assertRaisesRegex(RuntimeError, "no longer held"):
                    lease.require_active()
                with self.assertRaises(OSError):
                    os.fstat(fd)

    def assert_clone_lock_precommit_rollback(self, *, committed_weather):
        original = lifecycle.finish_claim
        injected = []

        def finish(db, config, status):
            original(db, config, status)
            self.assertEqual(status, "COMPLETE" if committed_weather else "FAILED")
            self.assertEqual(
                db.execute("SELECT state FROM stage8_execution_claim").fetchall(),
                [(status,)],
            )
            self.assertEqual(
                db.execute("SELECT status FROM recovery_checkpoint").fetchall(), [(status,)],
            )
            self.assertEqual(
                db.execute("SELECT status FROM recovery_attempt").fetchall(), [(status,)],
            )
            self.replace_clone_lock(config.lock)
            injected.append(status)

        runner = self.successful_runner if committed_weather else lambda command: {"returncode": 1}
        with patch.object(lifecycle, "finish_claim", side_effect=finish):
            with self.assertRaisesRegex(RuntimeError, "lock"):
                self.run_lifecycle(runner)
        self.assertEqual(injected, ["COMPLETE" if committed_weather else "FAILED"])
        self.assertEqual(self.state(), (("RUNNING", 1, 0), ("STARTED", None), [("CLAIMED",)]))
        with sqlite3.connect(self.weather) as db:
            self.assertEqual(
                db.execute("SELECT MAX(id) FROM import_batch").fetchone(),
                (self.starting_batch + int(committed_weather),),
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM sensor_observation WHERE timestamp_utc=?", (MISSING,)).fetchone(),
                (int(committed_weather),),
            )
        self.assert_flags_reset()

    def test_clone_lock_finalisation_precommit_replacement_rolls_back(self):
        self.assert_clone_lock_precommit_rollback(committed_weather=True)

    def test_clone_lock_failure_precommit_replacement_rolls_back(self):
        self.assert_clone_lock_precommit_rollback(committed_weather=False)

    def test_protected_database_rejection(self):
        for base in (
            Path("/mnt/weathercam/data"),
            Path("/mnt/weathercam/meteobridge-analysis/hws-stage8-production-clone-20261207T162932Z"),
            Path("/mnt/weathercam/meteobridge-analysis/hws-stage8-production-clone-20261208T084117Z"),
        ):
            with self.subTest(base=base):
                with self.assertRaisesRegex(RuntimeError, "prohibited"):
                    config_module.RehearsalConfig(base, self.config.authorisation_id)

    def test_symlink_database_rejection(self):
        alias = self.base / "alias"
        alias.mkdir()
        (alias / "weather.db").symlink_to(self.weather)
        (alias / "checkpoints.db").symlink_to(self.checkpoints)
        with self.assertRaisesRegex(RuntimeError, "Symbolic-link"):
            config_module.RehearsalConfig(alias, self.config.authorisation_id)

    def test_symlink_parent_rejection(self):
        alias = self.base / "alias"
        alias.symlink_to(self.base, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "Symbolic-link"):
            config_module.RehearsalConfig(alias, self.config.authorisation_id)

    def test_hardlink_database_rejection(self):
        alias = self.base / "weather-alias.db"
        os.link(self.weather, alias)
        with self.assertRaisesRegex(RuntimeError, "Hard-linked"):
            self.config.validate()

    def test_replaced_database_identity_rejection(self):
        self.weather.rename(self.base / "old-weather.db")
        self.weather.touch()
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            self.run_lifecycle(runner)
        runner.assert_not_called()

    def test_insecure_clone_permissions(self):
        self.weather.chmod(0o666)
        with self.assertRaisesRegex(RuntimeError, "ownership or permissions"):
            self.config.validate()

    def test_production_inode_alias_rejection(self):
        # Simulate a bind-mounted production alias using fixture inodes only.
        with patch.object(stage7_paths, "PRODUCTION_WEATHER", self.weather):
            with self.assertRaisesRegex(RuntimeError, "Production database"):
                self.config.validate()

    def test_preserved_clone_inode_alias_rejection(self):
        # No preserved database is opened: point the protection list at fixtures.
        with patch.object(config_module, "PRESERVED_BASES", (self.base,)):
            with self.assertRaisesRegex(RuntimeError, "Preserved Stage 8 database alias"):
                self.config.validate()

    def test_invalid_registered_clone_identity(self):
        with sqlite3.connect(self.checkpoints) as db:
            db.execute("UPDATE recovery_checkpoint SET station_id=1")
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            self.run_lifecycle(runner)
        runner.assert_not_called()

    def test_changed_missing_snapshot_rejected_before_runner(self):
        with sqlite3.connect(self.checkpoints) as db:
            db.execute("UPDATE recovery_attempt_missing_snapshot SET sensor_id=8")
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "snapshot identity mismatch"):
            self.run_lifecycle(runner)
        runner.assert_not_called()

    def test_no_batch_changed_weather_never_marks_failed(self):
        def runner(command):
            with sqlite3.connect(self.weather) as db:
                db.execute("DELETE FROM sensor_observation WHERE timestamp_utc=?", (HOUR,))
            return {"returncode": 1}
        with self.assertRaisesRegex(RuntimeError, "evidence changed"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def test_invalid_batch_provenance_never_finalises(self):
        changes = (
            "UPDATE import_batch SET source_system_id=1 WHERE id=8338",
            "UPDATE import_batch SET source_path='wrong' WHERE id=8338",
            "UPDATE import_batch SET selection_start='wrong' WHERE id=8338",
            "UPDATE import_batch SET selection_end='wrong' WHERE id=8338",
            "UPDATE import_batch SET status='failed' WHERE id=8338",
            "UPDATE import_batch SET rows_inserted=2 WHERE id=8338",
            "UPDATE sensor_observation SET import_batch_id=8337 WHERE import_batch_id=8338",
            "INSERT INTO sensor_observation VALUES(8,1796266800,1,8338)",
        )
        self.commit_recovery()
        for sql in changes:
            with self.subTest(sql=sql):
                with sqlite3.connect(self.weather) as db:
                    db.execute(sql)
                    db.commit()
                try:
                    with execution_lock(self.config.lock) as lease:
                        with self.assertRaises((RuntimeError, ValueError)):
                            verification.verify_stage8(self.config, 8338, lease, self.config.lock)
                    self.assert_unfinalised()
                finally:
                    with sqlite3.connect(self.weather) as db:
                        db.execute("DELETE FROM sensor_observation WHERE import_batch_id=8338 OR sensor_id=8")
                        db.execute("DELETE FROM sensor_observation WHERE timestamp_utc=?", (MISSING,))
                        db.execute("DELETE FROM import_batch WHERE id=8338")
                    self.commit_recovery()

    def test_failed_subprocess_invalid_committed_batch_not_failed(self):
        def runner(command):
            self.commit_recovery()
            with sqlite3.connect(self.weather) as db:
                db.execute("UPDATE import_batch SET selection_start='wrong' WHERE id=8338")
            return {"returncode": 1}
        with self.assertRaisesRegex(RuntimeError, "provenance mismatch"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def test_ambiguous_batches_rejected(self):
        def runner(command):
            self.commit_recovery()
            with sqlite3.connect(self.weather) as db:
                db.execute("INSERT INTO import_batch SELECT 8339,source_system_id,source_path,selection_start,selection_end,status,0 FROM import_batch WHERE id=8338")
            return {"returncode": 1}
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def test_success_without_batch_never_marks_failed(self):
        with self.assertRaisesRegex(RuntimeError, "produced no recovery batch"):
            self.run_lifecycle(lambda command: {"returncode": 0})
        self.assert_unfinalised()

    def test_finalisation_rollback(self):
        original = finaliser.finalise_production

        def failing(db, **kwargs):
            original(db, **kwargs)
            raise RuntimeError("Injected finalisation failure after both updates")

        with patch.object(finaliser, "finalise_production", side_effect=failing):
            with self.assertRaisesRegex(RuntimeError, "Injected finalisation"):
                self.run_lifecycle(self.successful_runner)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])
        with execution_lock(self.config.lock) as lease:
            result = verification.verify_stage8(self.config, 8338, lease, self.config.lock)
        self.assertEqual(result["decision"].status, "COMPLETE")

    def test_failure_transition_rollback(self):
        with sqlite3.connect(self.checkpoints) as db:
            db.executescript("""
                CREATE TRIGGER reject_failure BEFORE UPDATE ON recovery_checkpoint
                WHEN NEW.status='FAILED'
                BEGIN SELECT RAISE(ABORT,'Injected failure transition rollback'); END;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "Injected failure"):
            self.run_lifecycle(lambda command: {"returncode": 1})
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_execution_flags_disabled_by_default(self):
        for module in (lifecycle, worker, failure, verification, registered, handoff, adapter, coordinator):
            for name in ("EXECUTION_ENABLED", "FINALISATION_ENABLED", "TRANSITION_ENABLED"):
                if hasattr(module, name):
                    self.assertIs(getattr(module, name), False, (module.__name__, name))
        with self.assertRaisesRegex(RuntimeError, "remains disabled"):
            lifecycle.execute_verified_stage8_lifecycle(self.config)
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            lifecycle.finalise_verified_stage8(8338, None, None, self.config)
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            failure.transition_failed_attempt(self.config, confirmed_no_batch=True)
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            worker.run_guarded_subprocess(None, None, self.config)

    def test_no_configuration_never_uses_legacy_clone(self):
        with self.assertRaisesRegex(RuntimeError, "Explicit approved"):
            lifecycle.execute_single_use_stage8()
        with self.assertRaisesRegex(RuntimeError, "Explicit approved"):
            lifecycle.execute_mock_lifecycle(lambda command: {"returncode": 0})

    def test_mock_entry_rejects_nonfixture_location(self):
        with patch.object(config_module.RehearsalConfig, "validate", return_value=self.config):
            other = object.__new__(config_module.RehearsalConfig)
            object.__setattr__(other, "base", Path("/mnt/weathercam/meteobridge-analysis/new-rehearsal"))
            with self.assertRaisesRegex(RuntimeError, "isolated disposable"):
                other.require_fixture()

    def test_service_authorisation_still_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "credentials unavailable"):
                lifecycle.execute_single_use_stage8(self.config)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [])
        self.assertFalse(lifecycle.EXECUTION_ENABLED)
        self.assertFalse(lifecycle.FINALISATION_ENABLED)
        self.assertFalse(worker.EXECUTION_ENABLED)

    def test_service_authorisation_bound_to_clone_and_id(self):
        class Credential:
            st_mode = 0o100400

        content = (
            f"{service_auth.EXPECTED}\n"
            f"HWS_STAGE8_REHEARSAL_BASE={self.config.base}\n"
            f"HWS_STAGE8_AUTHORISATION_ID={self.config.authorisation_id}"
        )
        # No credential file is created; only in-memory content is supplied.
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.base)}):
            with patch.object(Path, "lstat", return_value=Credential()):
                with patch.object(Path, "read_text", return_value=content):
                    with patch.object(config_module, "require_config", return_value=self.config):
                        self.assertTrue(service_auth.check_service_authorisation(self.config))
                for bad in (service_auth.EXPECTED, content.replace(str(self.base), "/wrong"),
                            content.replace(self.config.authorisation_id, "wrong")):
                    with patch.object(Path, "read_text", return_value=bad):
                        with patch.object(config_module, "require_config", return_value=self.config):
                            with self.assertRaisesRegex(RuntimeError, "not authorised"):
                                service_auth.check_service_authorisation(self.config)

    def test_root_authorisation_format_ownership_and_permissions(self):
        content = (
            f"{root_auth.EXPECTED}\n"
            f"HWS_STAGE8_REHEARSAL_BASE={self.config.base}\n"
            f"HWS_STAGE8_AUTHORISATION_ID={self.config.authorisation_id}"
        )
        good = Mock(st_mode=0o100600, st_uid=0, st_gid=0)
        path = self.base / "never-created-authorisation.conf"
        with patch.object(Path, "lstat", return_value=good):
            with patch.object(Path, "read_text", return_value=content):
                self.assertTrue(root_auth.check_authorisation(path))
            with patch.object(Path, "read_text", return_value=root_auth.EXPECTED):
                with self.assertRaisesRegex(RuntimeError, "not authorised"):
                    root_auth.check_authorisation(path)
        for info in (Mock(st_mode=0o100600, st_uid=1000, st_gid=0),
                     Mock(st_mode=0o100640, st_uid=0, st_gid=0),
                     Mock(st_mode=0o120600, st_uid=0, st_gid=0)):
            with patch.object(Path, "lstat", return_value=info):
                with self.assertRaises(RuntimeError):
                    root_auth.check_authorisation(path)

    def test_guarded_subprocess_timeout_cleanup_is_mocked(self):
        process = Mock(pid=123456789)
        process.wait.side_effect = [subprocess.TimeoutExpired(["mock"], 120), 0]
        with execution_lock(self.config.lock) as lease:
            lifecycle.claim_authorisation(self.config, lease)
            with patch.object(worker, "EXECUTION_ENABLED", True):
                with patch.object(service_auth, "check_service_authorisation", return_value=True):
                    with patch.object(guarded, "protected_environment", return_value={}):
                        with patch("subprocess.Popen", return_value=process) as popen:
                            with patch("os.killpg") as killpg:
                                result = worker.run_guarded_subprocess(lease, self.config.lock, self.config)
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        killpg.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertFalse(worker.EXECUTION_ENABLED)

    def run_activated_mock(self, *, process=None, launch_error=None, cleanup_error=None):
        with ExitStack() as stack:
            stack.enter_context(patch.object(service_auth, "check_service_authorisation", return_value=True))
            stack.enter_context(patch.object(guarded, "protected_environment", return_value={}))
            popen = stack.enter_context(patch("subprocess.Popen", return_value=process, side_effect=launch_error))
            stack.enter_context(patch("os.killpg", side_effect=cleanup_error))
            result = lifecycle.execute_single_use_stage8(self.config)
        popen.assert_called_once()
        return result

    def assert_flags_reset(self):
        self.assertFalse(lifecycle.EXECUTION_ENABLED)
        self.assertFalse(lifecycle.FINALISATION_ENABLED)
        self.assertFalse(worker.EXECUTION_ENABLED)

    def test_single_use_entry_with_mocked_service_and_process(self):
        process = Mock(pid=123456789)

        def wait(timeout=None):
            if timeout is not None:
                self.commit_recovery()
            return 0

        process.wait.side_effect = wait
        result = self.run_activated_mock(process=process)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(self.state()[2], [("COMPLETE",)])
        self.assert_flags_reset()

    def test_real_adapter_mocked_launch_failure_reconciles(self):
        result = self.run_activated_mock(launch_error=OSError(errno.ENOENT, "Mock Popen failure"))
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("Mock Popen failure", result["subprocess"]["launch_error"])
        self.assert_flags_reset()

    def test_cleanup_error_never_marks_attempt_failed(self):
        process = Mock(pid=123456789)
        process.wait.side_effect = subprocess.TimeoutExpired(["mock"], 120)
        with self.assertRaisesRegex(OSError, "Mock cleanup failure"):
            self.run_activated_mock(
                process=process, cleanup_error=OSError(errno.EPERM, "Mock cleanup failure"),
            )
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])
        self.assert_flags_reset()

    def test_legacy_mocked_handoff_uses_single_use_lifecycle(self):
        with patch.object(service_auth, "check_service_authorisation", return_value=True):
            result = handoff.execute_registered_stage8_clone(self.successful_runner, self.config)
            self.assertEqual(result["status"], "COMPLETE")
            runner = Mock()
            with self.assertRaises(RuntimeError):
                handoff.execute_registered_stage8_clone(runner, self.config)
            runner.assert_not_called()
        self.assertEqual(self.state()[2], [("COMPLETE",)])

    def test_engine_fingerprint_failure_precedes_claim(self):
        self.engine.write_bytes(b"# Changed fixture engine.\n")
        runner = Mock()
        with self.assertRaisesRegex(RuntimeError, "fingerprint mismatch"):
            self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assertEqual(self.state()[2], [])

    def test_real_adapter_requires_claim_even_with_mocked_authorisation(self):
        with execution_lock(self.config.lock) as lease:
            with patch.object(worker, "EXECUTION_ENABLED", True):
                with patch.object(service_auth, "check_service_authorisation", return_value=True):
                    with patch("subprocess.Popen") as popen:
                        with self.assertRaisesRegex(RuntimeError, "claim required"):
                            worker.run_guarded_subprocess(lease, self.config.lock, self.config)
                        popen.assert_not_called()

    def test_weather_writer_excluded_during_finalisation(self):
        original = finaliser.finalise_production

        def finalise(db, **kwargs):
            with sqlite3.connect(self.weather, timeout=0) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    other.execute("BEGIN IMMEDIATE")
            return original(db, **kwargs)

        with patch.object(finaliser, "finalise_production", side_effect=finalise):
            self.assertEqual(self.run_lifecycle(self.successful_runner)["status"], "COMPLETE")

    def test_changed_weather_before_finalisation_never_completes(self):
        def runner(command):
            self.commit_recovery()
            with sqlite3.connect(self.weather) as db:
                db.execute("DELETE FROM sensor_observation WHERE timestamp_utc=?", (HOUR,))
            return {"returncode": 0}
        with self.assertRaisesRegex(RuntimeError, "evidence incomplete"):
            self.run_lifecycle(runner)
        self.assert_unfinalised()

    def credential_content(self, *, base=None, authorisation_id=None):
        return (
            f"{service_auth.EXPECTED}\n"
            f"HWS_STAGE8_REHEARSAL_BASE={base if base is not None else self.base}\n"
            f"HWS_STAGE8_AUTHORISATION_ID={authorisation_id if authorisation_id is not None else self.config.authorisation_id}"
        )

    @contextmanager
    def mocked_service_credential(self, content=None, mode=0o100400):
        credential = self.base / service_auth.CREDENTIAL_NAME
        previous_lstat = Path.lstat
        previous_read_text = Path.read_text
        text = self.credential_content() if content is None else content

        def lstat(path):
            if path == credential:
                return Mock(st_mode=mode)
            return previous_lstat(path)

        def read_text(path, *args, **kwargs):
            if path == credential:
                return text
            return previous_read_text(path, *args, **kwargs)

        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.base)}):
            with patch.object(Path, "lstat", lstat), patch.object(Path, "read_text", read_text):
                yield

    def service_arguments(self):
        return str(self.base), self.config.authorisation_id, str(self.config.lock)

    def test_service_entrypoint_accepts_matching_fixture_credentials(self):
        with self.mocked_service_credential():
            with patch.object(lifecycle, "execute_single_use_stage8", return_value={"status": "COMPLETE"}) as activate:
                self.assertEqual(service_entry.execute_service(*self.service_arguments()), {"status": "COMPLETE"})
        activate.assert_called_once()
        approved = activate.call_args.args[0]
        self.assertEqual((approved.base, approved.authorisation_id, approved.lock),
                         (self.base, self.config.authorisation_id, self.config.lock))
        self.assert_flags_reset()
        self.assertEqual(self.state()[2], [])

    def test_service_entrypoint_missing_credentials_rejected_before_authorisation(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(service_entry, "validate_stage8_service_boundary") as boundary:
                with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                    with self.assertRaisesRegex(RuntimeError, "credentials unavailable"):
                        service_entry.execute_service(*self.service_arguments())
        boundary.assert_not_called()
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_missing_credential_file(self):
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.base)}):
            with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                with self.assertRaises(FileNotFoundError):
                    service_entry.execute_service(*self.service_arguments())
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_invalid_credentials(self):
        for content in (
            "", service_auth.EXPECTED,
            self.credential_content().replace("ENABLED=1", "ENABLED=0"),
            self.credential_content() + "\nUNAPPROVED_EXTRA=1",
        ):
            with self.subTest(content=content):
                with self.mocked_service_credential(content):
                    with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                        with self.assertRaisesRegex(RuntimeError, "not authorised"):
                            service_entry.execute_service(*self.service_arguments())
                activate.assert_not_called()
        for mode in (0o120400, 0o100404):
            with self.subTest(mode=mode):
                with self.mocked_service_credential(mode=mode):
                    with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                        with self.assertRaisesRegex(RuntimeError, "credential|Credential"):
                            service_entry.execute_service(*self.service_arguments())
                activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_mismatched_clone_rejected_before_authorisation(self):
        with self.mocked_service_credential():
            with patch.object(service_entry, "validate_stage8_service_boundary") as boundary:
                with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                    with self.assertRaisesRegex(RuntimeError, "directory does not match"):
                        service_entry.execute_service(
                            str(self.base / "other"), self.config.authorisation_id, str(self.config.lock),
                        )
        boundary.assert_not_called()
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_invalid_authorisation_uuid(self):
        for identifier in ("not-a-uuid", self.config.authorisation_id.upper(),
                           self.config.authorisation_id.replace("-", "")):
            with self.subTest(identifier=identifier):
                with self.mocked_service_credential(self.credential_content(authorisation_id=identifier)):
                    with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                        with self.assertRaisesRegex(RuntimeError, "UUID"):
                            service_entry.execute_service(str(self.base), identifier, str(self.config.lock))
                activate.assert_not_called()
        with self.mocked_service_credential():
            with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                with self.assertRaisesRegex(RuntimeError, "UUID does not match"):
                    service_entry.execute_service(
                        str(self.base), "f0d09125-d0b1-42b9-ad65-68ea2e09a714", str(self.config.lock),
                    )
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_protected_clones_rejected(self):
        for base in (*config_module.PRESERVED_BASES, config_module.PROTECTED_ROOT):
            with self.subTest(base=base):
                with self.mocked_service_credential(self.credential_content(base=base)):
                    with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                        with self.assertRaisesRegex(RuntimeError, "prohibited"):
                            service_entry.execute_service(
                                str(base), self.config.authorisation_id, str(base / "stage8-execution.lock"),
                            )
                activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_wrong_lock_rejected(self):
        with self.mocked_service_credential():
            with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                with self.assertRaisesRegex(RuntimeError, "lock does not match"):
                    service_entry.execute_service(
                        str(self.base), self.config.authorisation_id, str(self.base / "other.lock"),
                    )
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_boundary_rejection_prevents_activation(self):
        with self.mocked_service_credential():
            with patch.object(service_entry, "validate_stage8_service_boundary",
                              return_value={"authorised": False, "execution_enabled": False}):
                with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                    with self.assertRaisesRegex(RuntimeError, "authorisation boundary"):
                        service_entry.execute_service(*self.service_arguments())
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_service_entrypoint_cli_reports_rejection_without_enabling_flags(self):
        args = [
            f"--rehearsal-base={self.base}",
            f"--authorisation-id={self.config.authorisation_id}",
            f"--lock-path={self.config.lock}",
        ]
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(service_entry.main(args), 1)
        self.assertIn("service refused", errors.getvalue())
        self.assert_flags_reset()
        with redirect_stderr(io.StringIO()), patch.object(lifecycle, "execute_single_use_stage8") as activate:
            with self.assertRaises(SystemExit) as exc:
                service_entry.main([])
        self.assertEqual(exc.exception.code, 2)
        activate.assert_not_called()
        self.assert_flags_reset()

    def test_root_precheck_accepts_explicit_instance_credential_path(self):
        path = self.base / f"never-created-authorisation-{self.config.authorisation_id}.conf"
        with patch.object(root_auth, "check_authorisation", return_value=True) as check:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(root_auth.main([f"--authorisation-file={path}"]), 0)
        check.assert_called_once_with(path)
        with patch.object(root_auth, "check_authorisation", side_effect=RuntimeError("Mock refusal")):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(root_auth.main([f"--authorisation-file={path}"]), 1)
        self.assertIn("DISABLED", output.getvalue())
        self.assert_flags_reset()

    def test_manifest_covers_dependencies_and_expected_destinations(self):
        verified = deployment.validate_manifest()
        targets = verified["targets"]
        self.assertEqual(
            targets[deployment.UNIT_SOURCE],
            Path("/etc/systemd/system/hws-stage8-davis-clone@.service"),
        )
        for source, target in targets.items():
            if source != deployment.UNIT_SOURCE:
                self.assertEqual(target, Path("/opt/hws-recovery") / source)
        for dependencies in verified["dependencies"].values():
            self.assertTrue(dependencies <= targets.keys())
        self.assertIn("sqlite_v3_recovery_stage8_service.py", targets)
        self.assertIn("sqlite_v3_recovery_stage8_failure.py", targets)
        self.assert_flags_reset()

    def test_incomplete_deployment_manifest_rejected(self):
        source = Path(deployment.__file__).parent
        content = (source / deployment.MANIFEST).read_text()
        fixture = self.base / "incomplete-manifest.txt"
        for omitted in (
            "sqlite_v3_recovery_stage8_config.py",
            "sqlite_v3_recovery_stage8_service.py",
            "sqlite_v3_recovery_stage8_failure.py",
            "sqlite_v3_recovery_production_verify_insertions.py",
        ):
            with self.subTest(omitted=omitted):
                fixture.write_text("\n".join(line for line in content.splitlines() if line != omitted))
                with self.assertRaisesRegex(RuntimeError, f"Incomplete deployment manifest:.*{omitted}"):
                    deployment.validate_manifest(source, fixture)
        self.assert_flags_reset()

    def test_deployment_manifest_missing_source_rejected(self):
        source = Path(deployment.__file__).parent
        content = (source / deployment.MANIFEST).read_text()
        fixture = self.base / "missing-source-manifest.txt"
        fixture.write_text(content + "\nnonexistent_stage8_dependency.py\n")
        with self.assertRaisesRegex(RuntimeError, "Deployment source missing"):
            deployment.validate_manifest(source, fixture)

    def test_deployment_manifest_fingerprint_mismatch_rejected(self):
        with patch.object(deployment.hashlib, "sha256", return_value=Mock(hexdigest=lambda: "wrong")):
            with self.assertRaisesRegex(RuntimeError, "trusted fingerprint"):
                deployment.validate_manifest()

    def test_engine_lock_missing_rejected_before_activation(self):
        self.engine_lock.unlink()
        with self.mocked_service_credential():
            with patch.object(lifecycle, "execute_single_use_stage8") as activate:
                with self.assertRaises(FileNotFoundError):
                    service_entry.execute_service(*self.service_arguments())
        activate.assert_not_called()
        self.assertFalse(self.engine_lock.exists())
        self.assertEqual(self.state()[2], [])
        self.assert_flags_reset()

    def test_engine_lock_aliases_rejected(self):
        alias = self.base / "engine-alias.lock"
        alias.symlink_to(self.engine_lock)
        with patch.object(worker, "ENGINE_LOCK", alias):
            with self.assertRaisesRegex(RuntimeError, "Symbolic-link engine lock"):
                worker.validate_engine_lock()
        alias.unlink()
        os.link(self.engine_lock, alias)
        with self.assertRaisesRegex(RuntimeError, "Invalid engine lock file identity"):
            worker.validate_engine_lock()

    def test_engine_lock_permissions_and_ownership_rejected(self):
        self.engine_lock.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "lock permissions"):
            worker.validate_engine_lock()
        self.engine_lock.chmod(0o600)
        original = os.fstat

        def incorrect_owner(fd):
            values = list(original(fd))
            values[4] = 0
            return os.stat_result(values)

        with patch("os.fstat", incorrect_owner):
            with self.assertRaisesRegex(RuntimeError, "lock ownership"):
                worker.validate_engine_lock()
        self.base.chmod(0o777)
        with self.assertRaisesRegex(RuntimeError, "Unsafe engine lock directory"):
            worker.validate_engine_lock()

    def test_engine_lock_nonregular_file_rejected_without_blocking(self):
        fifo = self.base / "not-an-engine-lock"
        os.mkfifo(fifo, 0o600)
        with patch.object(worker, "ENGINE_LOCK", fifo):
            with self.assertRaisesRegex(RuntimeError, "Invalid engine lock file identity"):
                worker.validate_engine_lock()

    def test_engine_lock_replacement_rejected(self):
        identity = worker.validate_engine_lock()
        self.engine_lock.rename(self.base / "old-engine.lock")
        self.engine_lock.touch(mode=0o600)
        with self.assertRaisesRegex(RuntimeError, "Engine lock identity changed"):
            worker.validate_engine_lock(identity)

    def test_engine_lock_replacement_before_spawn_prevents_process(self):
        def environment():
            self.engine_lock.rename(self.base / "old-engine.lock")
            self.engine_lock.touch(mode=0o600)
            return {}

        with execution_lock(self.config.lock) as lease:
            lifecycle.claim_authorisation(self.config, lease)
            with patch.object(worker, "EXECUTION_ENABLED", True):
                with patch.object(service_auth, "check_service_authorisation", return_value=True):
                    with patch.object(guarded, "protected_environment", side_effect=environment):
                        with patch("subprocess.Popen") as popen:
                            with self.assertRaisesRegex(RuntimeError, "Engine lock identity changed"):
                                worker.run_guarded_subprocess(lease, self.config.lock, self.config)
        popen.assert_not_called()
        self.assert_unfinalised()
        self.assert_flags_reset()

    @contextmanager
    def mocked_artifact_owner(self, path, uid=0, gid=0):
        previous_lstat = Path.lstat

        def lstat(candidate):
            info = previous_lstat(candidate)
            if candidate == path or path in candidate.parents:
                values = list(info)
                values[4:6] = [uid, gid]
                return os.stat_result(values)
            return info

        with patch.object(Path, "lstat", lstat):
            yield

    def test_deployment_metadata_and_fingerprints_in_staging_fixture(self):
        source = Path(deployment.__file__).parent
        verified = deployment.validate_manifest()
        staging = self.base / "staging"
        for policy in verified["directories"]:
            path = staging / policy.target.relative_to("/")
            path.mkdir(parents=True)
            path.chmod(policy.mode)
        for name, policy in verified["requirements"].items():
            path = staging / policy.target.relative_to("/")
            path.write_bytes((source / name).read_bytes())
            path.chmod(policy.mode)
        with self.mocked_artifact_owner(staging):
            deployment.validate_staging_metadata(verified, staging)
            policy = verified["requirements"]["sqlite_v3_recovery_stage8_service.py"]
            path = staging / policy.target.relative_to("/")
            with self.mocked_artifact_owner(path, uid=1000):
                with self.assertRaisesRegex(RuntimeError, "Invalid deployment ownership"):
                    deployment.validate_staging_metadata(verified, staging)
            with self.mocked_artifact_owner(path, gid=1000):
                with self.assertRaisesRegex(RuntimeError, "Invalid deployment ownership"):
                    deployment.validate_staging_metadata(verified, staging)
            path.chmod(0o664)
            with self.assertRaisesRegex(RuntimeError, "Invalid deployment permissions"):
                deployment.validate_staging_metadata(verified, staging)
            path.chmod(0o644)
            path.write_bytes(b"# Deliberately changed staging fixture.\n")
            with self.assertRaisesRegex(RuntimeError, "artifact fingerprint mismatch"):
                deployment.validate_staging_metadata(verified, staging)

    def test_deployment_artifact_aliases_rejected(self):
        artifact = self.base / "artifact.py"
        artifact.write_bytes(b"# Fixture.\n")
        policy = deployment.ArtifactRequirement(Path("/opt/hws-recovery/artifact.py"))
        alias = self.base / "artifact-alias.py"
        alias.symlink_to(artifact)
        with self.assertRaisesRegex(RuntimeError, "Symbolic-link deployment"):
            deployment.validate_artifact_metadata(alias, policy)
        alias.unlink()
        os.link(artifact, alias)
        with self.assertRaisesRegex(RuntimeError, "Hard-linked deployment"):
            deployment.validate_artifact_metadata(artifact, policy)

    def test_deployment_directory_permissions_rejected(self):
        path = self.base / "deployment-directory"
        path.mkdir(mode=0o755)
        policy = deployment.ArtifactRequirement(
            Path("/opt/hws-recovery"), mode=0o755, directory=True,
        )
        with self.mocked_artifact_owner(path):
            deployment.validate_artifact_metadata(path, policy)
            path.chmod(0o775)
            with self.assertRaisesRegex(RuntimeError, "Invalid deployment permissions"):
                deployment.validate_artifact_metadata(path, policy)

    def test_staging_metadata_requires_explicit_isolated_root(self):
        with self.assertRaisesRegex(RuntimeError, "isolated staging root"):
            deployment.validate_staging_metadata(deployment.validate_manifest(), Path("/"))

    def postcommit_identity_failure(self, status, runner):
        original = config_module.RehearsalConfig.validate

        def validate(config):
            result = original(config)
            with sqlite3.connect(self.checkpoints) as db:
                recorded = db.execute(
                    "SELECT status FROM recovery_checkpoint WHERE id=1"
                ).fetchone()[0]
            if recorded == status:
                raise RuntimeError("Injected post-commit identity failure")
            return result

        with patch.object(config_module.RehearsalConfig, "validate", validate):
            with self.assertRaisesRegex(RuntimeError, "post-commit identity failure"):
                self.run_lifecycle(runner)

    def test_postcommit_validation_preserves_committed_finalisation(self):
        self.postcommit_identity_failure("COMPLETE", self.successful_runner)
        self.assertEqual(self.state(), (("COMPLETE", 0, 1), ("COMPLETE", 8338), [("COMPLETE",)]))
        self.assert_flags_reset()

    def test_postcommit_validation_preserves_committed_failure(self):
        self.postcommit_identity_failure("FAILED", lambda command: {"returncode": 1})
        self.assertEqual(self.state(), (("FAILED", 1, 0), ("FAILED", None), [("FAILED",)]))
        self.assert_flags_reset()

    def test_systemd_template_clone_binding_and_sandbox(self):
        source = Path(deployment.__file__).parent
        settings = {}
        section = None
        for line in (source / deployment.UNIT_SOURCE).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("["):
                section = line[1:-1]
            else:
                key, value = line.split("=", 1)
                settings.setdefault((section, key), []).append(value)
        base = "/mnt/weathercam/meteobridge-analysis/hws-stage8-rehearsal-%i"
        self.assertEqual(settings[("Service", "ProtectSystem")], ["strict"])
        self.assertEqual(settings[("Service", "NoNewPrivileges")], ["yes"])
        self.assertEqual(settings[("Service", "Restart")], ["no"])
        self.assertEqual(settings[("Service", "RemainAfterExit")], ["yes"])
        self.assertEqual(settings[("Service", "UMask")], ["0077"])
        self.assertEqual(settings[("Unit", "AssertPathExists")], [
            str(deployment.ENGINE_LOCK),
        ])
        self.assertEqual(settings[("Unit", "StartLimitBurst")], ["1"])
        self.assertEqual(settings[("Unit", "StartLimitIntervalSec")], ["infinity"])
        self.assertEqual(settings[("Service", "ReadWritePaths")], [
            base, "/mnt/weathercam/meteobridge-analysis/sqlite-v3-recovery.lock",
        ])
        self.assertEqual(settings[("Service", "LoadCredential")], [
            "stage8-authorisation:/etc/weathercam/stage8-clone-authorisation-%i.conf",
        ])
        precheck = shlex.split(settings[("Service", "ExecStartPre")][0])
        self.assertEqual(precheck, [
            "+/usr/bin/python3", "-B", "/opt/hws-recovery/sqlite_v3_recovery_stage8_authorisation.py",
            "--authorisation-file=/etc/weathercam/stage8-clone-authorisation-%i.conf",
        ])
        command = shlex.split(settings[("Service", "ExecStart")][0])
        self.assertEqual(command[:3], [
            "/usr/bin/python3", "-B", "/opt/hws-recovery/sqlite_v3_recovery_stage8_service.py",
        ])
        self.assertEqual(command[3:], [
            f"--rehearsal-base={base}", "--authorisation-id=%i",
            f"--lock-path={base}/stage8-execution.lock",
        ])
        args = [argument.replace("%i", self.config.authorisation_id) for argument in command[3:]]
        with patch.object(service_entry, "execute_service", return_value={"status": "COMPLETE"}) as execute:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(service_entry.main(args), 0)
        expected_base = base.replace("%i", self.config.authorisation_id)
        execute.assert_called_once_with(
            expected_base, self.config.authorisation_id, f"{expected_base}/stage8-execution.lock",
        )
        self.assert_flags_reset()

    def test_safety_harness_blocks_database_network_and_process(self):
        for operation in (
            lambda: sqlite3.connect("/definitely-not-a-fixture.db"),
            lambda: socket.create_connection(("127.0.0.1", 9)),
            lambda: subprocess.Popen(["/bin/true"]),
        ):
            with self.assertRaises(AssertionError):
                operation()


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Stage8SafetyTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
