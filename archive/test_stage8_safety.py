#!/usr/bin/env python3
"""Fixture-only Stage 8 safety tests, discoverable by unittest and pytest."""

import errno
import copy
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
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
        "rollback_reader": "sqlite_v3_recovery_production_rollback_check",
        "host_preflight": "hws_stage8_host_preflight",
        "api_preflight": "hws_stage8_api_preflight",
        "manager_preflight": "hws_stage8_manager_preflight",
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

    def prepare_interrupted_worker(self, lease, *, returncode=1, batch=False):
        lifecycle.claim_authorisation(self.config, lease)
        registered.record_launch_intent(self.config, lease, self.starting_batch)
        registered.record_worker_outcome(self.config, lease, {"returncode": returncode})
        unit = f"hws-stage8-davis-clone@{self.config.authorisation_id}.service"
        self.identities.supervisor.stopped(unit)
        if batch:
            self.commit_recovery()
        return unit

    def reconciliation_grant(self, lease, *, action=None):
        result = verification.assess_reconciliation(
            self.config, lease, self.config.lock, action=action,
        )
        run = result["run"]
        grant = root_auth.ReconciliationGrant(
            version=1, purpose="RECONCILE_ONLY",
            operation_id="44444444-4444-4444-8444-444444444444",
            execution_id=run.execution_id, run_id=run.run_id, base=run.base,
            identities=run.identities, checkpoint_id=1, attempt_id=1,
            starting_batch=run.starting_batch, worker_boot_id=run.worker_boot_id,
            worker_unit=run.worker_unit, worker_invocation_id=run.worker_invocation_id,
            grant_boot_id=self.identities.supervisor.boot, issued_at=1800000000,
            expires_at=1800000300, action=action or result["proposed_action"],
            batch_id=result["batch_id"], evidence_digest=result["evidence_digest"],
            code_digest=config_module.reconciliation_code_digest(),
            generation="33333333-3333-4333-8333-333333333333",
            fence_version=1, launch_digest="a" * 64, supersedes=None,
        )
        grant = replace(grant, launch_digest=root_auth.canonical_digest(
            worker.reconciliation_launch_spec(grant),
        ))
        self.stack.enter_context(patch.object(
            root_auth, "time", SimpleNamespace(time=lambda: 1800000001),
        ))
        return grant

    def disposable_ledger(self, grant):
        root = self.guard.root / "root-ledger"
        root.mkdir(mode=0o750)
        root.chmod(0o750)
        generation = root / "generation"
        generation.write_text(grant.generation + "\n")
        generation.chmod(0o640)
        self.identities.root_artifacts.add(self.guard.root)
        self.identities.root_service_artifacts.update((
            root, generation, root / (grant.operation_id + ".json"),
        ))
        self.stack.enter_context(patch.object(root_auth, "LEDGER_ROOT", root))
        self.stack.enter_context(patch.object(root_auth, "os", self.identities.os))
        return root

    def consume_reconciliation(self, grant):
        state = self.identities.supervisor.self_snapshot(
            f"hws-stage8-reconcile-{grant.operation_id}.service", base=grant.base, grant=grant,
        )
        root_os = copy.copy(self.identities.os)
        root_os.geteuid = lambda: 0
        root_os.fchown = Mock()
        with patch.object(root_auth, "os", root_os):
            root_auth.burn_reconciliation_grant(
                grant, invocation_id=state.invocation_id, boot_id=state.boot_id,
                code_digest=grant.code_digest, launch_digest=state.launch_digest,
            )
        return state

    def apply_reconciliation(self, grant, lease):
        with (
            patch.object(lifecycle, "execute_single_use_stage8", side_effect=AssertionError("execution")),
            patch.object(worker, "prepare_subprocess", side_effect=AssertionError("engine preparation")),
            patch.object(worker, "validate_engine_lock", side_effect=AssertionError("engine lock")),
            patch("subprocess.Popen", side_effect=AssertionError("spawn")),
        ):
            result = lifecycle.reconcile_only(self.config, lease, self.config.lock, grant)
        self.assert_flags_reset()
        return result

    def test_recon_complete_uses_full_evidence_and_scoped_transaction(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, returncode=None, batch=True)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            result = self.apply_reconciliation(grant, lease)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(self.state(), (("COMPLETE", 0, 1), ("COMPLETE", 8338), [("COMPLETE",)]))
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(db.execute("""
                SELECT operation_id,action,outcome FROM stage8_reconciliation_operation
            """).fetchall(), [(grant.operation_id, "COMPLETE", "COMPLETE")])

    def test_recon_failed_has_no_automatic_retry(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            result = self.apply_reconciliation(grant, lease)
        self.assertEqual((result["status"], result["next_retry_at"]), ("FAILED", None))
        with sqlite3.connect(self.checkpoints) as db:
            retry, error = db.execute(
                "SELECT next_retry_at,last_error FROM recovery_checkpoint"
            ).fetchone()
            self.assertIsNone(retry)
            self.assertIn("reconciled failed worker", error)
            self.assertIn(grant.operation_id, error)

    def test_recon_explicit_abort_does_not_invent_exit_status(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, returncode=None)
            grant = self.reconciliation_grant(lease, action="ABORT_NO_BATCH")
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            self.apply_reconciliation(grant, lease)
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(db.execute("SELECT outcome FROM stage8_worker_run").fetchone(), ("UNKNOWN",))
            self.assertIn("reconciled aborted", db.execute(
                "SELECT last_error FROM recovery_attempt"
            ).fetchone()[0])

    def test_recon_success_and_unknown_no_batch_stay_review(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, returncode=0)
            result = verification.assess_reconciliation(self.config, lease, self.config.lock)
            self.assertEqual((result["decision"], result["proposed_action"]), ("REVIEW", "REVIEW"))
            with sqlite3.connect(self.checkpoints) as db:
                db.execute("UPDATE stage8_worker_run SET outcome='UNKNOWN'")
            with self.assertRaises(RuntimeError):
                verification.assess_reconciliation(
                    self.config, lease, self.config.lock, action="FAILED",
                )
        self.assert_unfinalised()

    def close_no_batch_for_rollback(self, *, action="FAILED", returncode=1):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, returncode=returncode)
            grant = self.reconciliation_grant(lease, action=action)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            self.apply_reconciliation(grant, lease)
        return grant

    def refresh_rollback_evidence(self):
        with closing(sqlite3.connect(self.checkpoints)) as db, closing(
            sqlite3.connect(self.weather)
        ) as weather:
            binding, launch_state, outcome = db.execute("""
                SELECT binding,launch_state,outcome FROM stage8_worker_run
            """).fetchone()
            binding = json.loads(binding)
            run = SimpleNamespace(
                starting_batch=binding["starting_batch"], as_dict=lambda: binding,
            )
            digest = verification.reconciliation_evidence_digest(
                None, run, launch_state, outcome, db, weather,
            )
            db.execute("UPDATE stage8_reconciliation_operation SET evidence_digest=?", (digest,))
            db.commit()

    def assert_rollback_rejected(self):
        try:
            findings = rollback_reader.check(self.weather, self.checkpoints)
        except RuntimeError as exc:
            self.assertIn("foreign-key violations", str(exc))
        else:
            self.assertTrue(any(decision in ("REVIEW", "HOLD") for _, decision, _ in findings))

    def assert_rollback_mutations_rejected(self, cases):
        snapshots = []
        for path in (self.weather, self.checkpoints):
            backup = path.with_suffix(".rollback-baseline")
            with closing(sqlite3.connect(path)) as source, closing(
                sqlite3.connect(backup)
            ) as destination:
                source.backup(destination)
            snapshots.append((path, backup))
        for label, kind, sql, parameters, refresh in cases:
            with self.subTest(case=label):
                try:
                    with closing(sqlite3.connect(getattr(self, kind))) as db:
                        db.execute(sql, parameters)
                        db.commit()
                    if refresh:
                        self.refresh_rollback_evidence()
                    self.assert_rollback_rejected()
                finally:
                    for path, backup in snapshots:
                        with closing(sqlite3.connect(backup)) as source, closing(
                            sqlite3.connect(path)
                        ) as destination:
                            source.backup(destination)

    def test_rollback_accepts_reconciled_failed_no_batch(self):
        self.close_no_batch_for_rollback()
        self.assertEqual(rollback_reader.check(self.weather, self.checkpoints), [])
        with sqlite3.connect(self.checkpoints) as db:
            db.execute("UPDATE recovery_attempt SET verified_inserted=0")
        self.assertEqual(rollback_reader.check(self.weather, self.checkpoints), [])

    def test_rollback_accepts_explicit_abort_with_unknown_outcome(self):
        self.close_no_batch_for_rollback(action="ABORT_NO_BATCH", returncode=None)
        self.assertEqual(rollback_reader.check(self.weather, self.checkpoints), [])

    def test_rollback_accepts_explicit_abort_with_successful_outcome(self):
        self.close_no_batch_for_rollback(action="ABORT_NO_BATCH", returncode=0)
        self.assertEqual(rollback_reader.check(self.weather, self.checkpoints), [])

    def test_rollback_legacy_null_batch_and_interruption_stay_unresolved(self):
        self.close_no_batch_for_rollback()
        self.assert_rollback_mutations_rejected([
            ("missing operation", "checkpoints",
             "DELETE FROM stage8_reconciliation_operation", (), False),
            ("missing claim", "checkpoints",
             "DELETE FROM stage8_execution_claim", (), False),
            ("missing binding", "checkpoints",
             "DELETE FROM stage8_worker_run", (), False),
            ("legacy schema", "checkpoints",
             "DROP TABLE stage8_reconciliation_operation", (), False),
            ("running checkpoint", "checkpoints",
             "UPDATE recovery_checkpoint SET status='RUNNING'", (), False),
            ("started attempt", "checkpoints",
             "UPDATE recovery_attempt SET status='STARTED'", (), False),
            ("unsupported terminal attempt", "checkpoints",
             "UPDATE recovery_attempt SET status='COMPLETE'", (), False),
        ])

    def test_rollback_operation_audit_requires_exact_binding_and_action(self):
        grant = self.close_no_batch_for_rollback()
        self.assert_rollback_mutations_rejected([
            ("wrong execution", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET execution_id=?", (grant.run_id,), False),
            ("wrong run", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET run_id=?", (grant.execution_id,), False),
            ("wrong outcome", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET outcome='COMPLETE'", (), False),
            ("wrong action", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET action='ABORT_NO_BATCH'", (), False),
            ("reused operation", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET operation_id=?", (grant.execution_id,), False),
            ("bad grant digest", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET grant_digest='not-a-hash'", (), False),
            ("different evidence", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET evidence_digest=?", ("0" * 64,), False),
            ("worker invocation reused", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET invocation_id=?", (grant.worker_invocation_id,), False),
            ("self supersession", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET supersedes=?", (grant.operation_id,), False),
            ("missing application time", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET applied_at=''", (), False),
            ("incomplete application time", "checkpoints",
             "UPDATE stage8_reconciliation_operation SET applied_at='2026-12-09'", (), False),
            ("incomplete audit schema", "checkpoints",
             "ALTER TABLE stage8_reconciliation_operation DROP COLUMN grant_digest", (), False),
            ("ambiguous operation", "checkpoints", """
                INSERT INTO stage8_reconciliation_operation
                SELECT '55555555-5555-4555-8555-555555555555',version,execution_id,
                       run_id,grant_digest,evidence_digest,action,outcome,
                       invocation_id,supersedes,applied_at
                FROM stage8_reconciliation_operation
             """, (), False),
        ])

    def test_rollback_claim_and_worker_state_must_match_terminal_attempt(self):
        self.close_no_batch_for_rollback()
        self.assert_rollback_mutations_rejected([
            ("claim not closed", "checkpoints",
             "UPDATE stage8_execution_claim SET state='CLAIMED'", (), False),
            ("claim boundary changed", "checkpoints",
             "UPDATE stage8_execution_claim SET starting_batch_id=8336", (), False),
            ("claim base changed", "checkpoints",
             "UPDATE stage8_execution_claim SET rehearsal_base='/unrelated'", (), False),
            ("binding digest changed", "checkpoints",
             "UPDATE stage8_worker_run SET binding_digest=?", ("0" * 64,), False),
            ("malformed binding", "checkpoints",
             "UPDATE stage8_worker_run SET binding='not-json'", (), False),
            ("duplicate binding fields", "checkpoints",
             "UPDATE stage8_worker_run SET binding=?", ('{"version":1,"version":1}',), False),
            ("unlaunched failed outcome", "checkpoints",
             "UPDATE stage8_worker_run SET launch_state='REGISTERED'", (), True),
            ("unknown failed outcome", "checkpoints",
             "UPDATE stage8_worker_run SET outcome='UNKNOWN'", (), True),
            ("successful failed outcome", "checkpoints",
             "UPDATE stage8_worker_run SET outcome='SUCCESS'", (), True),
        ])

    def test_rollback_rejects_unsupported_or_misbound_worker_schema(self):
        self.close_no_batch_for_rollback()
        with sqlite3.connect(self.checkpoints) as db:
            binding = json.loads(db.execute("SELECT binding FROM stage8_worker_run").fetchone()[0])
        cases = []
        for key, value in (
            ("version", 2), ("version", True), ("fixture", 1),
            ("execution_id", binding["run_id"]), ("starting_batch", 8336),
            ("base", "/tmp/../unrelated"), ("identities", [[1, 2]]),
            ("worker_unit", "other.service"), ("worker_invocation_id", "not-a-uuid"),
            ("cgroup", "/other.service"), ("cgroup_identity", []),
            ("bus_id", 1), ("manager_owner", "org.freedesktop.systemd1"),
        ):
            changed = dict(binding, **{key: value})
            cases.append((
                f"{key}={value!r}", "checkpoints",
                "UPDATE stage8_worker_run SET binding=?,binding_digest=?",
                (json.dumps(changed), root_auth.canonical_digest(changed)), True,
            ))
        self.assert_rollback_mutations_rejected(cases)

    def test_rollback_recomputes_complete_weather_and_snapshot_evidence(self):
        self.close_no_batch_for_rollback()
        self.assert_rollback_mutations_rejected([
            ("collector evidence changed", "weather",
             "UPDATE import_batch SET source_path='changed'", (), False),
            ("source evidence changed", "weather",
             "UPDATE source_system SET code='changed' WHERE id=1", (), False),
            ("snapshot boundary changed", "checkpoints",
             "UPDATE recovery_attempt_missing_snapshot SET starting_collector_batch_id=8336", (), False),
        ])

    def test_rollback_no_batch_requires_unchanged_boundary_and_snapshot(self):
        self.close_no_batch_for_rollback()
        self.assert_rollback_mutations_rejected([
            ("newer committed batch", "weather",
             "INSERT INTO import_batch VALUES(8338,1,'collector','','','completed',0)", (), True),
            ("boundary history absent", "weather",
             "DELETE FROM import_batch", (), True),
            ("different missing minute", "weather",
             "UPDATE sensor_observation SET timestamp_utc=? WHERE timestamp_utc=?",
             (MISSING, HOUR), True),
            ("snapshot outside boundary", "checkpoints",
             "UPDATE recovery_attempt_missing_snapshot SET starting_collector_batch_id=9999", (), True),
            ("snapshot absent", "checkpoints",
             "DELETE FROM recovery_attempt_missing_snapshot", (), True),
        ])

    def test_rollback_no_batch_requires_exact_terminal_accounting(self):
        self.close_no_batch_for_rollback()
        cases = []
        for table, field, value in (
            ("recovery_attempt", "verified_inserted", 1),
            ("recovery_attempt", "remaining_missing", 0),
            ("recovery_attempt", "attempt_number", 2),
            ("recovery_attempt", "completed_at", None),
            ("recovery_attempt", "last_error", "unverified no-batch closure"),
            ("recovery_checkpoint", "attempt_count", 2),
            ("recovery_checkpoint", "terminal_failure", 1),
            ("recovery_checkpoint", "next_retry_at", "2026-12-10T00:00:00+00:00"),
            ("recovery_checkpoint", "last_error", "unverified no-batch closure"),
            ("recovery_checkpoint", "updated_at", None),
            ("recovery_checkpoint", "inserted_total", 1),
        ):
            cases.append((
                f"{table}.{field}", "checkpoints",
                f"UPDATE {table} SET {field}=?", (value,), True,
            ))
        self.assert_rollback_mutations_rejected(cases)

    def test_rollback_reader_uses_read_snapshots_closes_and_never_resolves_recorded_base(self):
        self.close_no_batch_for_rollback()
        original = rollback_reader.readonly
        connections = []
        transactions = []
        before = (self.weather.read_bytes(), self.checkpoints.read_bytes())

        def capture(path):
            db = original(path)
            connections.append(db)
            return db

        def check_snapshot(db, name):
            transactions.append(db.in_transaction)

        with (
            patch.object(rollback_reader, "readonly", side_effect=capture),
            patch.object(rollback_reader, "check_database", side_effect=check_snapshot),
            patch.object(config_module, "_safe_path", side_effect=AssertionError("live target probe")),
        ):
            self.assertEqual(rollback_reader.check(self.weather, self.checkpoints), [])
        self.assertEqual(transactions, [True, True])
        self.assertEqual((self.weather.read_bytes(), self.checkpoints.read_bytes()), before)
        for db in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")
        connections.clear()
        with (
            patch.object(rollback_reader, "readonly", side_effect=capture),
            patch.object(rollback_reader, "check_database", side_effect=RuntimeError("fixture error")),
            self.assertRaisesRegex(RuntimeError, "fixture error"),
        ):
            rollback_reader.check(self.weather, self.checkpoints)
        for db in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")

    def test_rollback_preserves_existing_batch_provenance_regressions(self):
        from test_production_rollback_provenance import main

        with patch.object(tempfile, "tempdir", str(self.guard.root)), redirect_stdout(io.StringIO()):
            main()

    def host_preflight_provider(self):
        provider = Mock(spec=worker.SystemdSupervisor)
        provider.fixture = True
        provider.boot_id.side_effect = ["11111111-1111-4111-8111-111111111111"] * 2
        provider.manager.side_effect = [("a" * 32, ":1.1")] * 2
        provider._cgroup.return_value = ((71, 72), 1)
        return provider

    def inspect_host_fixture(self, provider):
        with (
            patch.object(host_preflight, "os", SimpleNamespace(geteuid=lambda: 1000)),
            patch.object(worker, "SystemdSupervisor", return_value=provider),
        ):
            return host_preflight.inspect_host()

    def test_host_preflight_default_and_import_are_inert(self):
        import runpy

        with (
            patch.object(worker, "SystemdSupervisor", side_effect=AssertionError("native adapter")),
            patch.object(host_preflight, "os", SimpleNamespace(
                geteuid=Mock(side_effect=AssertionError("native caller probe")),
            )),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(host_preflight.main([]), 2)
            imported = runpy.run_path(str(Path(__file__).with_name(
                "hws_stage8_host_preflight.py",
            )))
        self.assertIn("inspect_host", imported)
        result = json.loads(output.getvalue())
        self.assertEqual((result["decision"], result["baseline"]), ("REVIEW", "NOT_REQUESTED"))
        self.assertEqual(result["checks"], {})

    def test_host_preflight_refuses_root_before_adapter(self):
        with (
            patch.object(host_preflight, "os", SimpleNamespace(geteuid=lambda: 0)),
            patch.object(worker, "SystemdSupervisor", side_effect=AssertionError("native adapter")),
        ):
            result = host_preflight.inspect_host()
        self.assertEqual(result["baseline"], "NOT_OBSERVED")
        self.assertEqual(result["failure"]["check"], "caller_identity")
        self.assertEqual(result["failure"]["reason"], "unprivileged_caller_required")

    def test_host_preflight_observes_only_fixed_sequence_and_redacts(self):
        for populated in (0, 1):
            with self.subTest(populated=populated):
                provider = self.host_preflight_provider()
                provider._cgroup.return_value = ((71, 72), populated)
                result = self.inspect_host_fixture(provider)
                self.assertEqual(provider.mock_calls, [
                    call.boot_id(), call.manager(), call._cgroup("/system.slice"),
                    call.manager(), call.boot_id(),
                ])
                self.assertEqual((result["decision"], result["baseline"]), ("REVIEW", "OBSERVED"))
                self.assertIsNone(result["failure"])
                self.assertTrue(result["fixture"])
                for key in ("operational_ready", "activation_authorised", "restore_authorised"):
                    self.assertIs(result[key], False)
                self.assertEqual(result["manager_authentication"], {"uid": 0, "pid": 1})
                encoded = json.dumps(result)
                self.assertLess(len(encoded), 16384)
                for raw in ("11111111-1111-4111-8111-111111111111", "a" * 32, ":1.1"):
                    self.assertNotIn(raw, encoded)

    def test_host_preflight_rejects_drift_and_malformed_evidence(self):
        for key, values in (
            ("boot_id", ["invalid-boot"]),
            ("boot_id", ["11111111-1111-4111-8111-111111111111",
                         "22222222-2222-4222-8222-222222222222"]),
            ("manager", [("a" * 32, "org.freedesktop.systemd1")]),
            ("manager", [("a" * 32, ":1.1"), ("a" * 32, ":1.2")]),
            ("_cgroup", [((71, 72), True)]),
            ("_cgroup", [((71, 0), 0)]),
        ):
            with self.subTest(method=key, values=values):
                provider = self.host_preflight_provider()
                getattr(provider, key).side_effect = values
                result = self.inspect_host_fixture(provider)
                self.assertEqual((result["decision"], result["baseline"]), ("REVIEW", "NOT_OBSERVED"))
                self.assertIsNotNone(result["failure"])
                self.assertIs(result["operational_ready"], False)

    def test_host_preflight_stops_at_first_access_or_platform_failure(self):
        boot = "11111111-1111-4111-8111-111111111111"
        manager = ("a" * 32, ":1.1")
        secret = "PRIVATE_PAYLOAD_MUST_NOT_BE_RECORDED"
        for key, values, count in (
            ("boot_id", [PermissionError(errno.EACCES, secret)], 1),
            ("manager", [RuntimeError(secret)], 2),
            ("manager", [RuntimeError("Read-only system-bus observation failed")], 2),
            ("_cgroup", [OSError(errno.ENODEV, secret)], 3),
            ("_cgroup", [RuntimeError("Unified cgroup-v2 filesystem required")], 3),
            ("manager", [manager, RuntimeError(secret)], 4),
            ("boot_id", [boot, OSError(errno.ENOENT, secret)], 5),
        ):
            with self.subTest(method=key, count=count):
                provider = self.host_preflight_provider()
                getattr(provider, key).side_effect = values
                result = self.inspect_host_fixture(provider)
                self.assertEqual(len(provider.mock_calls), count)
                self.assertEqual(result["baseline"], "NOT_OBSERVED")
                self.assertNotIn(secret, json.dumps(result))
        provider = self.host_preflight_provider()
        provider.manager.side_effect = AssertionError("independent guard")
        with self.assertRaisesRegex(AssertionError, "independent guard"):
            self.inspect_host_fixture(provider)

    def test_host_preflight_reuses_only_exact_bus_authentication_calls(self):
        provider = worker.SystemdSupervisor()
        provider.fixture = True
        with (
            patch.object(provider, "boot_id", return_value="11111111-1111-4111-8111-111111111111"),
            patch.object(provider, "_cgroup", return_value=((71, 72), 1)),
            patch.object(provider, "_call", side_effect=[":1.1", "a" * 32, 0, 1] * 2) as transport,
            patch.object(provider, "snapshot", side_effect=AssertionError("worker snapshot")),
            patch.object(provider, "self_snapshot", side_effect=AssertionError("caller snapshot")),
            patch.object(provider, "activation_fence", side_effect=AssertionError("grant/jobs")),
            patch.object(provider, "_properties", side_effect=AssertionError("unit properties")),
            patch.object(provider, "_jobs", side_effect=AssertionError("unit jobs")),
            patch.object(provider, "_policy", side_effect=AssertionError("unit policy")),
            patch("sqlite3.connect", side_effect=AssertionError("database")),
            patch("subprocess.Popen", side_effect=AssertionError("real subprocess")),
            patch("socket.create_connection", side_effect=AssertionError("network")),
        ):
            result = self.inspect_host_fixture(provider)
        self.assertEqual(result["baseline"], "OBSERVED")
        prefix = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
        expected = [
            call(*prefix, "GetNameOwner", "s", ("org.freedesktop.systemd1",), "s"),
            call(*prefix, "GetId", "", (), "s"),
            call(*prefix, "GetConnectionUnixUser", "s", (":1.1",), "u"),
            call(*prefix, "GetConnectionUnixProcessID", "s", (":1.1",), "u"),
        ]
        self.assertEqual(transport.call_args_list, expected * 2)

    def test_host_preflight_rejects_non_root_or_non_pid1_manager(self):
        for uid, pid in ((1000, 1), (0, 42), (False, 1)):
            with self.subTest(uid=uid, pid=pid):
                provider = worker.SystemdSupervisor()
                provider.fixture = True
                with (
                    patch.object(provider, "boot_id", return_value="11111111-1111-4111-8111-111111111111"),
                    patch.object(provider, "_call", side_effect=[":1.1", "a" * 32, uid, pid]),
                    patch.object(provider, "_cgroup", side_effect=AssertionError("later observation")),
                ):
                    result = self.inspect_host_fixture(provider)
                self.assertEqual(result["failure"]["check"], "manager_before")
                self.assertEqual(result["failure"]["reason"], "manager_not_root_pid1")
                self.assertEqual(result["baseline"], "NOT_OBSERVED")

    def test_host_preflight_forbids_extra_cli_targets(self):
        for option in ("--unit=example.service", "--cgroup=/", "--address=unix:path=/tmp/bus"):
            with (
                self.subTest(option=option),
                patch.object(host_preflight, "inspect_host", side_effect=AssertionError("native probe")),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as stopped,
            ):
                host_preflight.main(["--inspect-host", option])
            self.assertEqual(stopped.exception.code, 2)
        provider = self.host_preflight_provider()
        with (
            patch.object(host_preflight, "os", SimpleNamespace(geteuid=lambda: 1000)),
            patch.object(worker, "SystemdSupervisor", return_value=provider),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(host_preflight.main(["--inspect-host"]), 2)
        self.assertEqual(json.loads(output.getvalue())["decision"], "REVIEW")

    def h2_replies(self):
        properties = {
            "Id": api_preflight.TARGET_UNIT, "Transient": True,
            "Type": "exec", "User": "mgs", "Group": "mgs",
            "ExecStart": [[
                "/usr/bin/sleep", ["/usr/bin/sleep", "90"], False, 0, 0, 0, 0, 0, 0, 0,
            ]],
            "Description": "SYNTHETIC_PRIVATE_PROPERTY",
        }
        for key in (
            "Environment", "EnvironmentFiles", "PassEnvironment", "LoadCredential",
            "LoadCredentialEncrypted", "SetCredential", "SetCredentialEncrypted",
            "ExecCondition", "ExecStartPre", "ExecStartPost", "ExecStop", "ExecStopPost",
        ):
            properties[key] = []
        variants = {
            key: {"type": (
                "b" if type(value) is bool else "s" if type(value) is str
                else "a(sasbttttuii)" if key.startswith("Exec")
                else "a(ss)" if "Credential" in key
                else "a(sb)" if key == "EnvironmentFiles" else "as"
            ), "data": value}
            for key, value in properties.items()
        }
        return [
            {"type": kind, "data": [value]}
            for kind, value in [
                ("s", ":1.1"), ("s", "a" * 32), ("u", 0), ("u", 1),
                ("o", "/org/freedesktop/systemd1/unit/fixture"),
                ("a{sv}", {"Id": variants.pop("Id")}), ("a{sv}", variants),
                ("s", ":1.1"), ("s", "a" * 32), ("u", 0), ("u", 1),
            ]
        ]

    @contextmanager
    def h2_observation_fixture(self, replies=None):
        replies = self.h2_replies() if replies is None else replies
        responses = [
            reply if isinstance(reply, BaseException) else json.dumps(reply)
            for reply in replies
        ]
        with (
            self.api_contract_transport([]) as (_, unused_transport),
            patch.object(api_preflight, "_capture", side_effect=responses) as capture,
        ):
            provider = api_preflight._provider()
            provider.fixture = True
            with (
                patch.object(api_preflight, "_provider", return_value=provider),
                patch.object(api_preflight, "os", SimpleNamespace(geteuid=lambda: 1000)),
                patch.object(provider, "boot_id", side_effect=[
                    "11111111-1111-4111-8111-111111111111",
                    "11111111-1111-4111-8111-111111111111",
                ]) as boot,
            ):
                yield provider, capture, boot
            unused_transport.assert_not_called()

    @contextmanager
    def h2_capture_fixture(self, chunks=None, status=0):
        chunks = {10: [b"synthetic reply", b""], 11: [b"private stderr", b""]} if chunks is None else chunks
        stdout, stderr = Mock(), Mock()
        stdout.fileno.return_value, stderr.fileno.return_value = 10, 11
        child = Mock(stdout=stdout, stderr=stderr)
        child.wait.return_value = status
        child.poll.return_value = None
        selector = Mock()
        entries = {}

        def register(stream, event, data):
            entries[stream] = SimpleNamespace(fd=stream.fileno(), fileobj=stream, data=data)

        def read(fd, size):
            value = chunks[fd].pop(0)
            self.assertLessEqual(len(value), size)
            return value

        selector.register.side_effect = register
        selector.unregister.side_effect = lambda stream: entries.pop(stream)
        selector.get_map.side_effect = lambda: entries
        selector.select.side_effect = lambda timeout: [(key, 1) for key in entries.values()]
        manager = Mock()
        manager.__enter__ = Mock(return_value=selector)
        manager.__exit__ = Mock(return_value=False)
        with (
            patch.object(api_preflight.subprocess, "Popen", return_value=child) as popen,
            patch.object(api_preflight, "selectors", SimpleNamespace(
                DefaultSelector=lambda: manager, EVENT_READ=1,
            )),
            patch.object(api_preflight, "os", SimpleNamespace(read=read)),
            patch.object(api_preflight, "time", SimpleNamespace(monotonic=lambda: 0)),
        ):
            yield child, selector, popen

    def test_h2_observer_default_import_root_and_cli_targets_are_inert(self):
        import runpy

        with (
            patch.object(api_preflight, "_provider", side_effect=AssertionError("native adapter")),
            patch.object(api_preflight, "os", SimpleNamespace(
                geteuid=Mock(side_effect=AssertionError("caller probe")),
            )),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(api_preflight.main([]), 2)
            runpy.run_path(str(Path(__file__).with_name("hws_stage8_api_preflight.py")))
        default = json.loads(output.getvalue())
        self.assertEqual((default["profile"], default["baseline"]), ("H2-API", "NOT_REQUESTED"))
        with (
            patch.object(api_preflight, "_provider", side_effect=AssertionError("root adapter")),
            patch.object(api_preflight, "os", SimpleNamespace(geteuid=lambda: 0)),
        ):
            result = api_preflight.inspect_host()
        self.assertEqual(result["failure"]["reason"], "unprivileged_caller_required")
        for option in ("--unit=other.service", "--include-jobs", "--address=unix:path=/tmp/bus"):
            with (
                self.subTest(option=option),
                patch.object(api_preflight, "inspect_host", side_effect=AssertionError("native probe")),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as stopped,
            ):
                api_preflight.main(["--inspect-host", option])
            self.assertEqual(stopped.exception.code, 2)

    def test_h2_observer_exact_sequence_and_redacted_review(self):
        with self.h2_observation_fixture() as (provider, capture, boot):
            result = api_preflight.inspect_host()
            self.assertEqual(provider.completed_queries, 11)
            self.assertEqual(boot.call_count, 2)
            commands = [entry.args[0] for entry in capture.call_args_list]
        self.assertEqual([command[9] for command in commands], [
            "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
            "GetUnit", "GetAll", "GetAll",
            "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
        ])
        self.assertEqual(commands[4][10:], ["s", api_preflight.TARGET_UNIT])
        self.assertEqual(commands[5][7], "/org/freedesktop/systemd1/unit/fixture")
        self.assertEqual(commands[6][10:], ["s", "org.freedesktop.systemd1.Service"])
        self.assertTrue(all(command[1:5] == [
            "--system", "--json=short", "--no-pager", "--timeout=5s",
        ] for command in commands))
        self.assertEqual((result["baseline"], result["decision"]), ("OBSERVED", "REVIEW"))
        self.assertEqual(result["target_kind"], "INERT_DIAGNOSTIC")
        self.assertEqual(result["job_api"], "NOT_ASSESSED")
        self.assertTrue(result["fixture"])
        self.assertIsNone(result["failure"])
        for key in ("operational_ready", "activation_authorised", "restore_authorised"):
            self.assertIs(result[key], False)
        encoded = json.dumps(result)
        for raw in ("a" * 32, ":1.1", "11111111-1111-4111-8111-111111111111",
                    "SYNTHETIC_PRIVATE_PROPERTY", "/usr/bin/sleep"):
            self.assertNotIn(raw, encoded)
        with self.h2_observation_fixture(), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(api_preflight.main(["--inspect-host"]), 2)
        self.assertEqual(json.loads(output.getvalue())["decision"], "REVIEW")

    def test_h2_observer_rejects_drift_malformed_replies_and_unsafe_target(self):
        cases = [
            (2, {"type": "u", "data": [1000]}, "manager_before"),
            (3, {"type": "u", "data": [True]}, "manager_before"),
            (4, {"type": "o", "data": ["/outside"]}, "unit_api"),
            (5, {"type": "a{sv}", "data": [[]]}, "unit_api"),
            (5, {"type": "a{sv}", "data": [{}, {}]}, "unit_api"),
            (6, {"type": "a{sv}", "data": [{"User": None}]}, "unit_api"),
            (6, {"type": "a{sv}", "data": [{}]}, "diagnostic_recipe"),
            (7, {"type": "s", "data": [":1.2"]}, "identity_continuity"),
            (8, {"type": "s", "data": ["b" * 32]}, "identity_continuity"),
        ]
        for index, replacement, phase in cases:
            with self.subTest(index=index):
                replies = self.h2_replies()
                replies[index] = replacement
                with self.h2_observation_fixture(replies):
                    result = api_preflight.inspect_host()
                self.assertEqual(result["failure"]["check"], phase)
                self.assertEqual(result["baseline"], "NOT_OBSERVED")
        for key, value in (
            ("User", "root"), ("Type", "oneshot"), ("Transient", 1),
            ("Environment", ["SECRET=synthetic"]),
            ("ExecStart", [["/usr/bin/true", ["/usr/bin/true"], False]]),
        ):
            with self.subTest(property=key):
                replies = self.h2_replies()
                replies[6]["data"][0][key]["data"] = value
                with self.h2_observation_fixture(replies) as (_, capture, boot):
                    result = api_preflight.inspect_host()
                    self.assertEqual((capture.call_count, boot.call_count), (7, 1))
                self.assertEqual(result["failure"]["check"], "diagnostic_recipe")
                self.assertNotIn("SECRET=synthetic", json.dumps(result))
        with self.h2_observation_fixture() as (_, _, boot):
            boot.side_effect = [
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
            ]
            self.assertEqual(api_preflight.inspect_host()["failure"]["check"], "identity_continuity")

    def test_h2_observer_rejects_extra_queries_and_unpinned_objects(self):
        with self.h2_observation_fixture() as (provider, capture, _):
            with self.assertRaises(api_preflight.ObservationFailure):
                provider._manager_call(("a" * 32, ":1.1"), "ListJobs", reply_type="a(usssoo)")
            capture.assert_not_called()
            manager = provider.manager()
            other = "hws-stage8-reconcile-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa.service"
            with self.assertRaises(api_preflight.ObservationFailure):
                provider._properties(manager, other)
            self.assertEqual(capture.call_count, 4)
            provider._manager_call(manager, "GetUnit", "s", api_preflight.TARGET_UNIT)
            with self.assertRaises(api_preflight.ObservationFailure):
                provider._call(
                    manager[1], "/org/freedesktop/systemd1/unit/other",
                    "org.freedesktop.DBus.Properties", "GetAll", "s",
                    ("org.freedesktop.systemd1.Unit",), "a{sv}",
                )
            self.assertEqual(capture.call_count, 5)
        with self.h2_observation_fixture() as (provider, capture, _):
            api_preflight.inspect_host()
            with self.assertRaises(api_preflight.ObservationFailure):
                provider.manager()
            self.assertEqual(capture.call_count, 11)

    def test_h2_observer_capture_limits_streams_and_closes_owned_pipes(self):
        command = ["/synthetic/never-executed"]
        with self.h2_capture_fixture() as (child, _, popen):
            self.assertEqual(api_preflight._capture(command), "synthetic reply")
            popen.assert_called_once_with(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, bufsize=0, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
            child.kill.assert_not_called()
            child.wait.assert_called_once_with(timeout=6)
            child.stdout.close.assert_called_once()
            child.stderr.close.assert_called_once()
        for descriptor, limit_name in ((10, "MAX_STDOUT"), (11, "MAX_STDERR")):
            with self.subTest(stream=descriptor):
                chunks = {10: [b""], 11: [b""]}
                chunks[descriptor] = [b"12345"]
                with (
                    self.h2_capture_fixture(chunks) as (child, _, _),
                    patch.object(api_preflight, limit_name, 4),
                ):
                    with self.assertRaisesRegex(api_preflight.ObservationFailure, "query_output_limit"):
                        api_preflight._capture(command)
                    child.kill.assert_called_once()
                    child.wait.assert_called_once_with(timeout=6)
                    child.stdout.close.assert_called_once()
                    child.stderr.close.assert_called_once()

    def test_h2_observer_capture_timeout_exit_and_cleanup_failures(self):
        for mode in ("select_timeout", "wait_timeout", "cleanup_timeout", "nonzero"):
            with self.subTest(mode=mode), self.h2_capture_fixture() as (child, selector, _):
                reason = "query_failed" if mode == "nonzero" else "query_timeout"
                if mode in ("select_timeout", "cleanup_timeout"):
                    selector.select.side_effect = lambda timeout: []
                if mode == "wait_timeout":
                    child.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 6), 0]
                if mode == "cleanup_timeout":
                    child.wait.side_effect = subprocess.TimeoutExpired("synthetic", 6)
                    reason = "child_cleanup_timeout"
                if mode == "nonzero":
                    child.wait.return_value = 3
                with self.assertRaisesRegex(api_preflight.ObservationFailure, reason):
                    api_preflight._capture(["/synthetic/never-executed"])
                self.assertEqual(child.kill.call_count, 0 if mode == "nonzero" else 1)
                child.stdout.close.assert_called_once()
                child.stderr.close.assert_called_once()

    def test_h2_observer_stops_at_transport_failure_and_sanitises_errors(self):
        secret = "PRIVATE_PAYLOAD_MUST_NOT_ESCAPE"
        for index in (0, 4, 5, 6, 7, 10):
            for error in (PermissionError(errno.EACCES, secret), RuntimeError(secret)):
                with self.subTest(index=index, error=type(error).__name__):
                    replies = self.h2_replies()
                    replies[index] = error
                    with self.h2_observation_fixture(replies) as (_, capture, boot):
                        result = api_preflight.inspect_host()
                        self.assertEqual(capture.call_count, index + 1)
                        self.assertEqual(boot.call_count, 1)
                    self.assertEqual(result["baseline"], "NOT_OBSERVED")
                    self.assertNotIn(secret, json.dumps(result))
        with self.h2_observation_fixture([AssertionError("independent guard")]):
            with self.assertRaisesRegex(AssertionError, "independent guard"):
                api_preflight.inspect_host()

    def test_h2_observer_requires_trusted_busctl_before_capture(self):
        with self.h2_observation_fixture() as (_, capture, _):
            worker.BUSCTL.chmod(0o720)
            result = api_preflight.inspect_host()
            capture.assert_not_called()
        self.assertEqual(result["failure"]["reason"], "untrusted_busctl")
        self.assertEqual(result["baseline"], "NOT_OBSERVED")

    @contextmanager
    def m1_observation_fixture(self, replies=None):
        if replies is None:
            replies = self.h2_replies()[:4] + [{
                "type": "v", "data": [{"type": "as", "data": [
                    "/etc/systemd/system", "/PRIVATE_FIXTURE_CUSTOM_PATH",
                    "/run/systemd/system",
                ]}],
            }] + self.h2_replies()[7:]
        responses = [
            reply if isinstance(reply, (str, BaseException)) else json.dumps(reply)
            for reply in replies
        ]
        with (
            self.api_contract_transport([]) as (_, unused_transport),
            patch.object(manager_preflight, "_capture", side_effect=responses) as capture,
        ):
            provider = manager_preflight._provider()
            provider.fixture = True
            with (
                patch.object(manager_preflight, "_provider", return_value=provider),
                patch.object(manager_preflight, "os", SimpleNamespace(geteuid=lambda: 1000)),
                patch.object(provider, "boot_id", side_effect=[
                    "11111111-1111-4111-8111-111111111111",
                    "11111111-1111-4111-8111-111111111111",
                ]) as boot,
            ):
                yield provider, capture, boot, replies
            unused_transport.assert_not_called()

    def test_m1_observer_default_import_root_and_cli_are_inert(self):
        import runpy

        with (
            patch.object(manager_preflight, "_provider", side_effect=AssertionError("adapter")),
            patch.object(manager_preflight, "os", SimpleNamespace(
                geteuid=Mock(side_effect=AssertionError("caller probe")),
            )),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(manager_preflight.main([]), 2)
            runpy.run_path(str(Path(__file__).with_name("hws_stage8_manager_preflight.py")))
        default = json.loads(output.getvalue())
        self.assertEqual(default["baseline"], "NOT_REQUESTED")
        for uid in (0, -1, True):
            with (
                self.subTest(uid=uid),
                patch.object(manager_preflight, "_provider", side_effect=AssertionError("adapter")),
                patch.object(manager_preflight, "os", SimpleNamespace(geteuid=lambda: uid)),
            ):
                result = manager_preflight.inspect_host()
            self.assertEqual(result["failure"]["reason"], "unprivileged_caller_required")
        for option in ("--unit=other.service", "--property=Environment", "--address=/tmp/bus"):
            with (
                self.subTest(option=option),
                patch.object(manager_preflight, "inspect_host", side_effect=AssertionError("probe")),
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit),
            ):
                manager_preflight.main(["--inspect-host", option])

    def test_m1_observer_exact_pinned_sequence_and_private_path_redaction(self):
        with self.m1_observation_fixture() as (provider, capture, boot, _):
            result = manager_preflight.inspect_host()
            self.assertEqual((provider.completed_queries, capture.call_count, boot.call_count), (9, 9, 2))
            commands = [entry.args[0] for entry in capture.call_args_list]
        self.assertEqual([command[9] for command in commands], [
            "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
            "Get", "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
        ])
        self.assertEqual(commands[4][6:], [
            ":1.1", "/org/freedesktop/systemd1", "org.freedesktop.DBus.Properties",
            "Get", "ss", "org.freedesktop.systemd1.Manager", "UnitPath",
        ])
        self.assertTrue(all(command[1:5] == [
            "--system", "--json=short", "--no-pager", "--timeout=5s",
        ] for command in commands))
        self.assertEqual((result["profile"], result["baseline"], result["decision"]),
                         ("M1-MANAGER-UNITPATH", "OBSERVED", "REVIEW"))
        self.assertTrue(result["fixture"])
        self.assertIsNone(result["failure"])
        self.assertEqual(result["unit_path"]["entries"], ["/etc/systemd/system", "/run/systemd/system"])
        self.assertEqual(result["unit_path"]["unexpected_count"], 1)
        self.assertFalse(result["unit_path"]["standard_paths_only"])
        for raw in ("/PRIVATE_FIXTURE_CUSTOM_PATH", ":1.1", "a" * 32,
                    "11111111-1111-4111-8111-111111111111"):
            self.assertNotIn(raw, json.dumps(result))
        for key in ("operational_ready", "activation_authorised", "restore_authorised"):
            self.assertIs(result[key], False)
        with self.m1_observation_fixture(), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(manager_preflight.main(["--inspect-host"]), 2)
        self.assertEqual(json.loads(output.getvalue())["decision"], "REVIEW")

    def test_m1_observer_rejects_identity_drift_at_first_evidence(self):
        for index, replacement in (
            (2, {"type": "u", "data": [True]}),
            (3, {"type": "u", "data": [1000]}),
            (5, {"type": "s", "data": [":1.2"]}),
            (6, {"type": "s", "data": ["b" * 32]}),
            (7, {"type": "u", "data": [1000]}),
            (8, {"type": "u", "data": [2]}),
        ):
            with self.subTest(index=index):
                with self.m1_observation_fixture() as (_, _, _, replies):
                    replies = copy.deepcopy(replies)
                replies[index] = replacement
                with self.m1_observation_fixture(replies) as (_, capture, boot, _):
                    result = manager_preflight.inspect_host()
                    self.assertEqual((capture.call_count, boot.call_count), (index + 1, 1))
                self.assertEqual(result["baseline"], "NOT_OBSERVED")
                self.assertIsNone(result["unit_path"])
                self.assertIsNone(result["identity_digest"])
        with self.m1_observation_fixture() as (_, _, boot, _):
            boot.side_effect = [
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
            ]
            result = manager_preflight.inspect_host()
        self.assertEqual(result["failure"]["reason"], "identity_changed")
        self.assertIsNone(result["unit_path"])

    def test_m1_observer_rejects_variant_path_and_json_contract_violations(self):
        invalid = [
            {"type": "as", "data": [[]]},
            {"type": "v", "data": []},
            {"type": "v", "data": [{"type": "s", "data": "/etc/systemd/system"}]},
            {"type": "v", "data": [{"type": "as", "data": [True]}]},
            {"type": "v", "data": [{"type": "as", "data": ["relative"]}]},
            {"type": "v", "data": [{"type": "as", "data": ["/etc/../private"]}]},
            {"type": "v", "data": [{"type": "as", "data": ["/etc/\nPRIVATE"]}]},
            {"type": "v", "data": [{"type": "as", "data": ["/" + "x" * 4096]}]},
            {"type": "v", "data": [{"type": "as", "data": ["/etc/systemd/system"] * 65}]},
            '{"type":"v","type":"v","data":[{"type":"as","data":[]}]}',
            '{"type":"v","data":[{"type":"as","data":[],"data":[]}]}',
        ]
        with self.m1_observation_fixture() as (_, _, _, replies):
            original = copy.deepcopy(replies)
        for replacement in invalid:
            with self.subTest(replacement=repr(replacement)[:80]):
                replies = copy.deepcopy(original)
                replies[4] = replacement
                with self.m1_observation_fixture(replies) as (_, capture, boot, _):
                    result = manager_preflight.inspect_host()
                    self.assertEqual((capture.call_count, boot.call_count), (5, 1))
                self.assertEqual(result["failure"]["check"], "unit_path")
                self.assertIsNone(result["unit_path"])
                self.assertNotIn("PRIVATE", json.dumps(result))
        for paths in ([], ["/" + "x" * 4095], ["/etc/systemd/system"] * 64):
            with self.subTest(count=len(paths)):
                replies = copy.deepcopy(original)
                replies[4]["data"][0]["data"] = paths
                with self.m1_observation_fixture(replies):
                    result = manager_preflight.inspect_host()
                self.assertEqual(result["baseline"], "OBSERVED")
                self.assertEqual(result["unit_path"]["count"], len(paths))

    def test_m1_observer_refuses_other_queries_and_exhausted_budget(self):
        with self.m1_observation_fixture() as (provider, capture, _, _):
            manager = provider.manager()
            for destination, method, arguments in (
                (manager[1], "GetAll", ("org.freedesktop.systemd1.Manager",)),
                (manager[1], "Get", ("org.freedesktop.systemd1.Manager", "Environment")),
                (":1.999", "Get", ("org.freedesktop.systemd1.Manager", "UnitPath")),
                ("org.freedesktop.systemd1", "Get", ("org.freedesktop.systemd1.Manager", "UnitPath")),
            ):
                with self.subTest(method=method, destination=destination):
                    with self.assertRaises(manager_preflight.ObservationFailure):
                        provider._call(
                            destination, "/org/freedesktop/systemd1",
                            "org.freedesktop.DBus.Properties", method, "ss", arguments, "v",
                        )
                    self.assertEqual(capture.call_count, 4)
            provider.unit_paths(manager)
            provider.manager()
            with self.assertRaises(manager_preflight.ObservationFailure):
                provider.manager()
            self.assertEqual(capture.call_count, 9)

    def test_m1_observer_failures_are_private_and_stop_without_retries(self):
        with self.m1_observation_fixture() as (_, _, _, replies):
            original = copy.deepcopy(replies)
        for index in (0, 4, 5, 8):
            for error in (
                PermissionError(errno.EACCES, "PRIVATE_FIXTURE_ERROR"),
                RuntimeError("PRIVATE_FIXTURE_ERROR"),
                manager_preflight.ObservationFailure("PRIVATE_FIXTURE_ERROR"),
            ):
                with self.subTest(index=index, category=type(error).__name__):
                    replies = copy.deepcopy(original)
                    replies[index] = error
                    with self.m1_observation_fixture(replies) as (_, capture, boot, _):
                        result = manager_preflight.inspect_host()
                        self.assertEqual((capture.call_count, boot.call_count), (index + 1, 1))
                    self.assertNotIn("PRIVATE_FIXTURE_ERROR", json.dumps(result))
                    self.assertEqual(result["baseline"], "NOT_OBSERVED")
        with self.m1_observation_fixture([AssertionError("independent guard")]):
            with self.assertRaisesRegex(AssertionError, "independent guard"):
                manager_preflight.inspect_host()
        with self.m1_observation_fixture() as (_, capture, boot, _):
            worker.BUSCTL.chmod(0o720)
            result = manager_preflight.inspect_host()
            self.assertEqual((capture.call_count, boot.call_count), (0, 1))
        self.assertEqual(result["failure"]["reason"], "untrusted_busctl")

    def test_m1_observer_uses_shared_bounded_capture_and_owned_cleanup(self):
        for mode in ("stdout_limit", "stderr_limit", "timeout", "nonzero", "cleanup_timeout"):
            with self.subTest(mode=mode), self.m1_observation_fixture() as (_, capture, boot, _):
                chunks = {10: [b""], 11: [b""]}
                limit = "MAX_STDERR" if mode == "stderr_limit" else "MAX_STDOUT"
                if mode.endswith("_limit"):
                    chunks[11 if mode == "stderr_limit" else 10] = [b"12345"]
                with (
                    self.h2_capture_fixture(chunks) as (child, selector, popen),
                    patch.object(api_preflight, limit, 4),
                ):
                    if mode in ("timeout", "cleanup_timeout"):
                        selector.select.side_effect = lambda timeout: []
                    if mode == "cleanup_timeout":
                        child.wait.side_effect = subprocess.TimeoutExpired("synthetic", 6)
                    if mode == "nonzero":
                        child.wait.return_value = 3
                    capture.side_effect = api_preflight._capture
                    result = manager_preflight.inspect_host()
                    self.assertEqual((capture.call_count, boot.call_count), (1, 1))
                    self.assertEqual(child.kill.call_count, 0 if mode == "nonzero" else 1)
                    child.stdout.close.assert_called_once()
                    child.stderr.close.assert_called_once()
                    self.assertEqual(popen.call_args.kwargs["env"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                self.assertEqual(result["failure"]["reason"], {
                    "stdout_limit": "query_output_limit", "stderr_limit": "query_output_limit",
                    "timeout": "query_timeout", "nonzero": "query_failed",
                    "cleanup_timeout": "child_cleanup_timeout",
                }[mode])

    def test_recon_live_descendant_cannot_be_replaced_by_reaped_parent(self):
        with execution_lock(self.config.lock) as lease:
            unit = self.prepare_interrupted_worker(lease)
            provider = self.identities.supervisor
            provider.states[unit] = replace(provider.states[unit], populated=1)
            with self.assertRaisesRegex(RuntimeError, "empty subtree"):
                verification.assess_reconciliation(self.config, lease, self.config.lock)
        self.assert_unfinalised()

    def test_recon_same_boot_identity_reuse_and_disappearance_refused(self):
        with execution_lock(self.config.lock) as lease:
            unit = self.prepare_interrupted_worker(lease)
            provider = self.identities.supervisor
            original = provider.states[unit]
            changes = (
                {"invocation_id": "55555555-5555-4555-8555-555555555555"},
                {"cgroup_identity": (71, 999)},
                {"cgroup_identity": None, "populated": None},
                {"policy_digest": "b" * 64},
                {"main_pid": 1234},
                {"bus_id": "2" * 32, "manager_owner": ":1.2"},
            )
            for change in changes:
                with self.subTest(change=change):
                    provider.states[unit] = replace(original, **change)
                    with self.assertRaises(RuntimeError):
                        verification.assess_reconciliation(self.config, lease, self.config.lock)
        self.assert_unfinalised()

    def test_recon_revocation_and_jobs_are_independent_requirements(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            provider = self.identities.supervisor
            for revoked, queued in ((False, False), (True, True)):
                with self.subTest(revoked=revoked, queued=queued):
                    provider.revoked, provider.queued = revoked, queued
                    with self.assertRaises(RuntimeError):
                        verification.assess_reconciliation(self.config, lease, self.config.lock)
        self.assert_unfinalised()

    def test_recon_verified_reboot_requires_fresh_current_boot_grant(self):
        with execution_lock(self.config.lock) as lease:
            unit = self.prepare_interrupted_worker(lease)
            provider = self.identities.supervisor
            provider.boot = "66666666-6666-4666-8666-666666666666"
            provider.states[unit] = replace(
                provider.states[unit], boot_id=provider.boot,
                invocation_id="77777777-7777-4777-8777-777777777777",
                cgroup="", cgroup_identity=None, populated=None,
            )
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            with self.assertRaises(RuntimeError):
                self.consume_reconciliation(replace(grant, grant_boot_id=grant.worker_boot_id))
            self.consume_reconciliation(grant)
            self.assertEqual(self.apply_reconciliation(grant, lease)["status"], "FAILED")

    def test_recon_legacy_binding_and_corruption_are_not_adopted(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            with sqlite3.connect(self.checkpoints) as db:
                db.execute("UPDATE stage8_worker_run SET binding_digest=?", ("0" * 64,))
            with self.assertRaisesRegex(RuntimeError, "binding changed"):
                verification.assess_reconciliation(self.config, lease, self.config.lock)
            with sqlite3.connect(self.checkpoints) as db:
                db.execute("DROP TABLE stage8_worker_run")
            with self.assertRaisesRegex(RuntimeError, "Legacy attempt"):
                verification.assess_reconciliation(self.config, lease, self.config.lock)
        self.assert_unfinalised()

    def test_recon_launch_intent_is_durable_and_not_replayed(self):
        with execution_lock(self.config.lock) as lease:
            lifecycle.claim_authorisation(self.config, lease)
            registered.record_launch_intent(self.config, lease, self.starting_batch)
            with self.assertRaisesRegex(RuntimeError, "already consumed"):
                registered.record_launch_intent(self.config, lease, self.starting_batch)
            with sqlite3.connect(self.checkpoints) as db:
                self.assertEqual(db.execute(
                    "SELECT launch_state,outcome FROM stage8_worker_run"
                ).fetchone(), ("LAUNCH_INTENT", "UNKNOWN"))

    def test_recon_lease_replaced_after_intent_commit_prevents_runner(self):
        original = registered.record_launch_intent

        def replaced_after_commit(config, lease, starting_batch):
            original(config, lease, starting_batch)
            self.replace_clone_lock(config.lock)

        runner = Mock(return_value={"returncode": 1})
        with patch.object(registered, "record_launch_intent", replaced_after_commit):
            with self.assertRaisesRegex(RuntimeError, "lock"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assert_unfinalised()

    def test_recon_registration_failure_prevents_claim_and_launch(self):
        runner = Mock()
        with patch.object(worker, "capture_worker_run", side_effect=RuntimeError("no containment")):
            with self.assertRaisesRegex(RuntimeError, "no containment"):
                self.run_lifecycle(runner)
        runner.assert_not_called()
        self.assertEqual(self.state()[2], [])

    def test_recon_readonly_assessment_with_wal_preserves_database_rows(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            for path in (self.weather, self.checkpoints):
                with sqlite3.connect(path) as db:
                    self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            before = self.state()
            connect = config_module.RehearsalConfig.connect
            modes = []

            def observed_connect(config, kind, *, writable=False):
                modes.append((kind, writable))
                return connect(config, kind, writable=writable)

            with patch.object(config_module.RehearsalConfig, "connect", observed_connect):
                result = verification.assess_reconciliation(self.config, lease, self.config.lock)
            self.assertEqual(result["proposed_action"], "FAILED")
            self.assertEqual(self.state(), before)
            self.assertEqual({kind for kind, writable in modes}, {"weather", "checkpoints"})
            self.assertFalse(any(writable for kind, writable in modes))
            with sqlite3.connect(self.checkpoints) as db:
                self.assertIsNone(db.execute("""
                    SELECT name FROM sqlite_master WHERE name='stage8_reconciliation_operation'
                """).fetchone())
            self.assertTrue(Path(str(self.checkpoints) + "-shm").is_file())

    def test_recon_grant_parser_rejects_wrong_purpose_target_types_and_aliases(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
        self.assertEqual(root_auth.parse_reconciliation_grant(json.dumps(grant.as_dict())), grant)
        changes = (
            {"purpose": "EXECUTE"}, {"version": True}, {"attempt_id": 2},
            {"starting_batch": True}, {"base": grant.base + "/../clone"},
            {"batch_id": 8338}, {"expires_at": grant.issued_at + 3601},
            {"operation_id": grant.execution_id}, {"unknown": "field"},
        )
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises((ValueError, RuntimeError)):
                    root_auth.parse_reconciliation_grant(json.dumps({**grant.as_dict(), **change}))
        content = json.dumps(grant.as_dict())
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            root_auth.parse_reconciliation_grant('{"version":1,' + content[1:])

    def test_recon_root_ledger_replay_and_missing_generation_fail_closed(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            with self.assertRaises(FileExistsError):
                self.consume_reconciliation(grant)
            (ledger / "generation").unlink()
            with self.assertRaises(FileNotFoundError):
                self.apply_reconciliation(grant, lease)
            self.assertTrue((ledger / (grant.operation_id + ".json")).exists())
        self.assert_unfinalised()

    def test_recon_receipt_alias_mode_tamper_and_wrong_invocation_refused(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            state = self.consume_reconciliation(grant)
            receipt = ledger / (grant.operation_id + ".json")
            saved = receipt.read_bytes()
            context = lifecycle.ReconciliationContext(grant, state.invocation_id)
            for mode in (0o600, 0o660):
                receipt.chmod(mode)
                with self.assertRaises(RuntimeError):
                    context.validate(self.config, lease)
            receipt.chmod(0o640)
            receipt.write_text("{}")
            with self.assertRaises(RuntimeError):
                context.validate(self.config, lease)
            receipt.write_bytes(saved)
            alias = ledger / "alias"
            os.link(receipt, alias)
            with self.assertRaises(RuntimeError):
                context.validate(self.config, lease)
            alias.unlink()
            unit = f"hws-stage8-reconcile-{grant.operation_id}.service"
            self.identities.supervisor.states[unit] = replace(
                state, invocation_id="88888888-8888-4888-8888-888888888888",
            )
            with self.assertRaises(RuntimeError):
                context.validate(self.config, lease)
        self.assert_unfinalised()

    def test_recon_partial_root_write_is_permanently_burned(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            with patch.object(self.identities.os, "write", side_effect=OSError("disk failure"), create=True):
                with self.assertRaisesRegex(OSError, "disk failure"):
                    self.consume_reconciliation(grant)
            self.assertTrue((ledger / (grant.operation_id + ".json")).exists())
            with self.assertRaises(FileExistsError):
                self.consume_reconciliation(grant)
        self.assert_unfinalised()

    def test_recon_expiry_and_evidence_drift_keep_claimed_state(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            state = self.consume_reconciliation(grant)
            with patch.object(root_auth, "time", SimpleNamespace(time=lambda: grant.expires_at)):
                with self.assertRaisesRegex(RuntimeError, "stale"):
                    lifecycle.ReconciliationContext(grant, state.invocation_id).validate(self.config, lease)
            with sqlite3.connect(self.checkpoints) as db:
                db.execute("UPDATE recovery_attempt_missing_snapshot SET starting_collector_batch_id=8336")
            with self.assertRaisesRegex(RuntimeError, "evidence changed"):
                self.apply_reconciliation(grant, lease)
        self.assert_unfinalised()
        self.assertEqual(self.state()[2], [("CLAIMED",)])

    def test_recon_precommit_fence_loss_rolls_back_but_keeps_weather_and_burn(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, batch=True)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            original = lifecycle.ReconciliationContext.record_operation

            def lose_fence(context, db, status):
                original(context, db, status)
                self.identities.supervisor.revoked = False

            with patch.object(lifecycle.ReconciliationContext, "record_operation", lose_fence):
                with self.assertRaises(RuntimeError):
                    self.apply_reconciliation(grant, lease)
            self.assertTrue((ledger / (grant.operation_id + ".json")).exists())
        self.assert_unfinalised()
        with sqlite3.connect(self.weather) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM import_batch WHERE id=8338").fetchone(), (1,))
        with sqlite3.connect(self.checkpoints) as db:
            self.assertIsNone(db.execute("""
                SELECT name FROM sqlite_master WHERE name='stage8_reconciliation_operation'
            """).fetchone())

    def test_recon_precommit_lease_replacement_rolls_back(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            original = lifecycle.ReconciliationContext.record_operation

            def replace_lease(context, db, status):
                original(context, db, status)
                self.replace_clone_lock(self.config.lock)

            with patch.object(lifecycle.ReconciliationContext, "record_operation", replace_lease):
                with self.assertRaisesRegex(RuntimeError, "lock"):
                    self.apply_reconciliation(grant, lease)
        self.assert_unfinalised()

    def test_recon_precommit_sql_failure_does_not_unburn_grant(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            with patch.object(
                lifecycle.ReconciliationContext, "record_operation",
                side_effect=sqlite3.OperationalError("injected SQL failure"),
            ):
                with self.assertRaisesRegex(sqlite3.OperationalError, "injected SQL"):
                    self.apply_reconciliation(grant, lease)
            with self.assertRaises(FileExistsError):
                self.consume_reconciliation(grant)
            self.assertTrue((ledger / (grant.operation_id + ".json")).exists())
        self.assert_unfinalised()

    def test_recon_terminal_replay_cannot_duplicate_accounting(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, batch=True)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            self.apply_reconciliation(grant, lease)
            saved = self.state()
            with self.assertRaises(RuntimeError):
                self.apply_reconciliation(grant, lease)
            self.assertEqual(self.state(), saved)

    def test_recon_untyped_context_and_nonfixture_synthetic_provider_refused(self):
        with execution_lock(self.config.lock) as lease:
            with self.assertRaisesRegex(RuntimeError, "Concrete"):
                lifecycle.require_mutation(self.config, lambda: True, lease=lease)
        with patch.object(
            config_module.RehearsalConfig, "require_fixture",
            side_effect=RuntimeError("not a fixture"),
        ):
            with self.assertRaisesRegex(RuntimeError, "not a fixture"):
                worker.supervisor(self.config)

    def test_recon_cli_dispatch_never_falls_through_to_execution(self):
        args = [
            "--reconcile-only", f"--rehearsal-base={self.base}",
            f"--authorisation-id={self.config.authorisation_id}",
            f"--lock-path={self.config.lock}",
        ]
        with (
            patch.object(service_entry, "execute_service", side_effect=AssertionError("execute")),
            patch.object(service_entry, "execute_reconciliation", return_value={"status": "FAILED"}) as reconcile,
            redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(service_entry.main(args), 1)
            reconcile.assert_not_called()
            self.assertEqual(service_entry.main(args + [
                "--operation-id=44444444-4444-4444-8444-444444444444",
            ]), 1)
            reconcile.assert_called_once()

    def test_recon_root_preflight_opens_no_database_and_starts_no_worker(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
        self.disposable_ledger(grant)
        credentials = self.guard.root / "grant-sources"
        credentials.mkdir(mode=0o700)
        source = credentials / f"stage8-reconciliation-{grant.operation_id}.json"
        source.write_text(json.dumps(grant.as_dict()))
        source.chmod(0o600)
        self.identities.root_artifacts.update((credentials, source))
        root_os = copy.copy(self.identities.os)
        root_os.geteuid = lambda: 0
        root_os.fchown = Mock()
        with (
            patch.object(root_auth, "RECONCILIATION_GRANTS", credentials),
            patch.object(root_auth, "os", root_os),
            patch.object(service_auth, "read_service_reconciliation_grant", return_value=grant),
            patch.object(config_module.RehearsalConfig, "connect", side_effect=AssertionError("DB open")),
            patch.object(service_entry, "execute_service", side_effect=AssertionError("execute")),
            patch("subprocess.Popen", side_effect=AssertionError("spawn")),
        ):
            result = service_entry.reconciliation_preflight(
                grant.base, grant.execution_id, str(self.config.lock), grant.operation_id,
            )
        self.assertEqual(result, {"status": "CONSUMED"})

    def test_recon_same_invocation_cannot_retry_after_transaction_failure(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            with patch.object(
                lifecycle.ReconciliationContext, "record_operation",
                side_effect=sqlite3.OperationalError("transaction rejected"),
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    self.apply_reconciliation(grant, lease)
            with self.assertRaisesRegex(RuntimeError, "already attempted"):
                self.apply_reconciliation(grant, lease)
        self.assert_unfinalised()

    def test_recon_checkpoint_restore_does_not_restore_root_permission(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, batch=True)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            previous = self.checkpoints.read_bytes()
            self.apply_reconciliation(grant, lease)
            self.checkpoints.write_bytes(previous)
            self.assert_unfinalised()
            with self.assertRaises(FileExistsError):
                self.consume_reconciliation(grant)
            with self.assertRaisesRegex(RuntimeError, "already attempted"):
                self.apply_reconciliation(grant, lease)

    def test_recon_precommit_snapshot_drift_is_seen_in_the_writer_transaction(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            original = lifecycle.ReconciliationContext.record_operation

            def change_snapshot(context, db, status):
                original(context, db, status)
                db.execute("UPDATE recovery_attempt_missing_snapshot SET starting_collector_batch_id=8336")

            with patch.object(lifecycle.ReconciliationContext, "record_operation", change_snapshot):
                with self.assertRaisesRegex(RuntimeError, "evidence changed"):
                    self.apply_reconciliation(grant, lease)
        self.assert_unfinalised()
        with sqlite3.connect(self.checkpoints) as db:
            self.assertEqual(db.execute("""
                SELECT starting_collector_batch_id FROM recovery_attempt_missing_snapshot
            """).fetchone(), (8337,))

    def test_recon_precommit_accounting_drift_rolls_back_completion(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease, batch=True)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            original = lifecycle.ReconciliationContext.record_operation

            def corrupt_accounting(context, db, status):
                original(context, db, status)
                db.execute("UPDATE recovery_checkpoint SET inserted_total=99")

            with patch.object(lifecycle.ReconciliationContext, "record_operation", corrupt_accounting):
                with self.assertRaisesRegex(RuntimeError, "evidence changed"):
                    self.apply_reconciliation(grant, lease)
        self.assert_unfinalised()

    def test_recon_grant_does_not_accept_a_different_run_or_identity(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            self.disposable_ledger(grant)
            state = self.consume_reconciliation(grant)
            for change in (
                {"run_id": "99999999-9999-4999-8999-999999999999"},
                {"identities": ((1, 2), *grant.identities[1:])},
                {"code_digest": "0" * 64},
                {"generation": "99999999-9999-4999-8999-999999999999"},
                {"action": "ABORT_NO_BATCH"},
            ):
                with self.subTest(change=change):
                    context = lifecycle.ReconciliationContext(replace(grant, **change), state.invocation_id)
                    with self.assertRaises(RuntimeError):
                        context.validate(self.config, lease)
        self.assert_unfinalised()

    def test_recon_receipt_requires_both_file_and_directory_durability(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            with patch.object(self.identities.os, "fsync", side_effect=[None, OSError("directory sync")], create=True):
                with self.assertRaisesRegex(OSError, "directory sync"):
                    self.consume_reconciliation(grant)
            self.assertTrue((ledger / (grant.operation_id + ".json")).is_file())
            with self.assertRaises(FileExistsError):
                self.consume_reconciliation(grant)

    def test_recon_superseding_grant_requires_a_valid_consumed_predecessor(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            self.consume_reconciliation(grant)
            fresh = replace(
                grant, operation_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                supersedes=grant.operation_id,
            )
            fresh = replace(fresh, launch_digest=root_auth.canonical_digest(
                worker.reconciliation_launch_spec(fresh),
            ))
            self.identities.root_service_artifacts.add(ledger / (fresh.operation_id + ".json"))
            self.consume_reconciliation(fresh)
            self.assertEqual(self.apply_reconciliation(fresh, lease)["status"], "FAILED")

    def test_recon_partial_burn_requires_new_grant_without_deleting_old_marker(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
            ledger = self.disposable_ledger(grant)
            with patch.object(self.identities.os, "write", side_effect=OSError("partial burn"), create=True):
                with self.assertRaisesRegex(OSError, "partial burn"):
                    self.consume_reconciliation(grant)
            predecessor = ledger / (grant.operation_id + ".json")
            self.assertEqual(predecessor.read_bytes(), b"")
            fresh = replace(
                grant, operation_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                supersedes=grant.operation_id,
            )
            fresh = replace(fresh, launch_digest=root_auth.canonical_digest(
                worker.reconciliation_launch_spec(fresh),
            ))
            self.identities.root_service_artifacts.add(ledger / (fresh.operation_id + ".json"))
            self.consume_reconciliation(fresh)
            self.assertEqual(self.apply_reconciliation(fresh, lease)["status"], "FAILED")
            self.assertEqual(predecessor.read_bytes(), b"")

    def test_recon_separate_credential_rejects_execution_credential_and_alias(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
        credentials = self.guard.root / "credentials"
        credentials.mkdir(mode=0o700)
        (credentials / service_auth.CREDENTIAL_NAME).write_text(
            root_auth.EXPECTED + f"\nHWS_STAGE8_REHEARSAL_BASE={grant.base}\n"
            f"HWS_STAGE8_AUTHORISATION_ID={grant.execution_id}\n"
        )
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(credentials)}):
            with self.assertRaises(FileNotFoundError):
                service_auth.read_service_reconciliation_grant()
            path = credentials / service_auth.RECONCILIATION_CREDENTIAL
            path.write_text(json.dumps(grant.as_dict()))
            path.chmod(0o400)
            self.assertEqual(service_auth.read_service_reconciliation_grant(), grant)
            original = credentials / "original"
            path.rename(original)
            path.symlink_to(original)
            with self.assertRaisesRegex(RuntimeError, "Symlinked"):
                service_auth.read_service_reconciliation_grant()

    def test_recon_busctl_whitelist_json_and_environment_are_fail_closed(self):
        binary_root = self.guard.root / "trusted-bin"
        binary_root.mkdir(mode=0o700)
        binary = binary_root / "busctl"
        binary.write_bytes(b"fixture; never executed")
        self.identities.root_artifacts.update((self.guard.root, binary_root, binary))
        provider = worker.SystemdSupervisor()
        with patch.object(worker, "BUSCTL", binary), patch("subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "whitelisted"):
                provider._call(
                    ":1.1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
                    "StartUnit", "ss", ("untrusted.service", "replace"), "o",
                )
            run.assert_not_called()
            run.return_value = SimpleNamespace(stdout='{"type":"s","data":["' + "1" * 32 + '"]}')
            self.assertEqual(provider._bus("GetId"), "1" * 32)
            command = run.call_args.args[0]
            self.assertEqual(command[:5], [
                str(binary), "--system", "--json=short", "--no-pager", "--timeout=5s",
            ])
            self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            run.return_value = SimpleNamespace(stdout='{"type":"s","data":"ambiguous"}')
            with self.assertRaisesRegex(RuntimeError, "JSON"):
                provider._bus("GetId")

    @contextmanager
    def api_contract_transport(self, replies):
        """Synthetic busctl JSON contracts, not recorded host responses."""
        root = Path(tempfile.mkdtemp(prefix="api-contract-bin-", dir=self.guard.root))
        binary = root / "busctl"
        binary.write_bytes(b"synthetic contract fixture; never executed")
        self.identities.root_artifacts.update((self.guard.root, root, binary))
        results = [
            reply if isinstance(reply, BaseException) else SimpleNamespace(
                stdout=reply if isinstance(reply, str) else json.dumps(reply),
            )
            for reply in replies
        ]
        with patch.object(worker, "BUSCTL", binary), patch("subprocess.run", side_effect=results) as run:
            yield worker.SystemdSupervisor(), run

    def test_api_contract_properties_preserve_complex_values_and_query_order(self):
        unit = f"hws-stage8-reconcile-{self.config.authorisation_id}.service"
        path = "/org/freedesktop/systemd1/unit/fixture"
        command = ["/usr/bin/true", ["/usr/bin/true"], False, 0, 0, 0, 0, 0, 0, 0]
        unit_properties = {"ActiveState": {"type": "s", "data": "inactive"}}
        service_properties = {
            "ExecStart": {"type": "a(sasbttttuii)", "data": [command]},
            "LoadCredential": {"type": "a(ss)", "data": [["fixture", "/fixture-only/credential"]]},
            "RestrictAddressFamilies": {"type": "(bas)", "data": [True, ["AF_UNIX"]]},
            "EnvironmentFiles": {"type": "a(sb)", "data": [["/fixture-only/env", False]]},
            "Environment": {"type": "as", "data": []},
            "UMask": {"type": "u", "data": 0o77},
        }
        replies = [
            {"type": "o", "data": [path]},
            {"type": "a{sv}", "data": [unit_properties]},
            {"type": "a{sv}", "data": [service_properties]},
        ]
        with self.api_contract_transport(replies) as (provider, run):
            properties = provider._properties(("a" * 32, ":1.1"), unit)
            self.assertEqual(properties, {
                name: variant["data"]
                for name, variant in {**unit_properties, **service_properties}.items()
            })
            self.assertEqual(provider._commands(properties["ExecStart"]), [["/usr/bin/true"]])
            self.assertIs(properties["RestrictAddressFamilies"][0], True)
            self.assertIs(properties["EnvironmentFiles"][0][1], False)
            self.assertIs(type(properties["UMask"]), int)
            prefix = [
                str(worker.BUSCTL), "--system", "--json=short", "--no-pager",
                "--timeout=5s", "call", ":1.1",
            ]
            options = {
                "check": True, "capture_output": True, "text": True, "timeout": 6,
                "env": {"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            }
            self.assertEqual(run.call_args_list, [
                call([
                    *prefix, "/org/freedesktop/systemd1",
                    "org.freedesktop.systemd1.Manager", "GetUnit", "s", unit,
                ], **options),
                *[
                    call([
                        *prefix, path, "org.freedesktop.DBus.Properties",
                        "GetAll", "s", interface,
                    ], **options)
                    for interface in (
                        "org.freedesktop.systemd1.Unit", "org.freedesktop.systemd1.Service",
                    )
                ],
            ])
        for invalid in (
            ["/usr/bin/true", ["/different"], False],
            ["/usr/bin/true", ["/usr/bin/true"], 0],
        ):
            with self.subTest(command=invalid):
                reply = {"type": "a{sv}", "data": [{
                    "ExecStart": {"type": "a(sasbttttuii)", "data": [invalid]},
                }]}
                with self.api_contract_transport([replies[0], replies[1], reply]) as (provider, run):
                    properties = provider._properties(("a" * 32, ":1.1"), unit)
                    with self.assertRaisesRegex(RuntimeError, "command policy"):
                        provider._commands(properties["ExecStart"])
                    self.assertEqual(run.call_count, 3)

    def test_api_contract_properties_reject_malformed_replies_and_conflicts(self):
        unit = f"hws-stage8-reconcile-{self.config.authorisation_id}.service"
        lookup = {"type": "o", "data": ["/org/freedesktop/systemd1/unit/fixture"]}
        properties = {"type": "a{sv}", "data": [{
            "ActiveState": {"type": "s", "data": "inactive"},
        }]}
        cases = [
            [{"type": "s", "data": ["/org/freedesktop/systemd1/unit/fixture"]}],
            [{"type": "o", "data": ["/unapproved/object"]}],
            [lookup, {"type": "a{sv}", "data": [[]]}],
            [lookup, {"type": "a{sv}", "data": [{}, {}]}],
            [lookup, {"type": "a{sv}", "data": [{}], "unexpected": True}],
            [lookup, {"type": "a{sv}", "data": [{"ActiveState": None}]}],
            [lookup, {"type": "a{sv}", "data": [{"ActiveState": {"type": "s"}}]}],
            [lookup, properties, {"type": "a{sv}", "data": [{
                "ActiveState": {"type": "s", "data": "active"},
            }]}],
            [lookup, "not JSON"],
        ]
        for replies in cases:
            with self.subTest(replies=replies):
                with self.api_contract_transport(replies) as (provider, run):
                    with self.assertRaises((RuntimeError, ValueError)):
                        provider._properties(("a" * 32, ":1.1"), unit)
                    self.assertEqual(run.call_count, len(replies))
        with self.api_contract_transport([]) as (provider, run):
            for invalid in ("dbus.service", unit + "/extra", None):
                with self.subTest(unit=invalid), self.assertRaises(ValueError):
                    provider._properties(("a" * 32, ":1.1"), invalid)
            run.assert_not_called()

    def test_api_contract_jobs_preserve_exact_target_and_reject_bad_shapes(self):
        unit = f"hws-stage8-reconcile-{self.config.authorisation_id}.service"
        job = [
            7, "unrelated-fixture.service", "start", "waiting",
            "/org/freedesktop/systemd1/job/7", "/org/freedesktop/systemd1/unit/fixture",
        ]
        cases = [
            ([], False), ([job], False), ([[job[0], unit, *job[2:]]], True),
            ({}, True), ([False], True), ([job[:-1]], True),
            ([[True, *job[1:]]], True), ([[job[0], False, *job[2:]]], True),
        ]
        for rows, rejected in cases:
            with self.subTest(rows=rows):
                with self.api_contract_transport([
                    {"type": "a(usssoo)", "data": [rows]},
                ]) as (provider, run):
                    if rejected:
                        with self.assertRaises(RuntimeError):
                            provider._jobs(("a" * 32, ":1.1"), unit)
                    else:
                        self.assertIsNone(provider._jobs(("a" * 32, ":1.1"), unit))
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(run.call_args.args[0], [
                        str(worker.BUSCTL), "--system", "--json=short", "--no-pager",
                        "--timeout=5s", "call", ":1.1", "/org/freedesktop/systemd1",
                        "org.freedesktop.systemd1.Manager", "ListJobs",
                    ])
        with self.api_contract_transport([{"type": "as", "data": [[]]}]) as (provider, run):
            with self.assertRaisesRegex(RuntimeError, "JSON"):
                provider._jobs(("a" * 32, ":1.1"), unit)
            self.assertEqual(run.call_count, 1)

    def test_api_contract_transport_failures_stop_without_retry_or_activation(self):
        unit = f"hws-stage8-reconcile-{self.config.authorisation_id}.service"
        prefix = [
            {"type": "o", "data": ["/org/freedesktop/systemd1/unit/fixture"]},
            {"type": "a{sv}", "data": [{}]},
        ]
        secret = "SYNTHETIC_STDERR_MUST_NOT_ESCAPE"
        for completed in range(3):
            failures = (
                subprocess.CalledProcessError(1, ["never-executed"], output=secret, stderr=secret),
                subprocess.TimeoutExpired(["never-executed"], 6, output=secret, stderr=secret),
                PermissionError(errno.EACCES, "synthetic access denial"),
            )
            for failure in failures:
                with self.subTest(completed=completed, error=type(failure).__name__):
                    with self.api_contract_transport([*prefix[:completed], failure]) as (provider, run):
                        expected = OSError if isinstance(failure, OSError) else RuntimeError
                        with self.assertRaises(expected) as stopped:
                            provider._properties(("a" * 32, ":1.1"), unit)
                        self.assertNotIn(secret, str(stopped.exception))
                        self.assertEqual(run.call_count, completed + 1)
                        self.assertEqual(
                            [entry.args[0][9] for entry in run.call_args_list],
                            ["GetUnit", "GetAll", "GetAll"][:completed + 1],
                        )

    def test_recon_manager_must_authenticate_as_root_pid_one(self):
        provider = worker.SystemdSupervisor()
        for uid, pid in ((1000, 1), (0, 1234), (False, 1)):
            with self.subTest(uid=uid, pid=pid):
                with patch.object(provider, "_bus", side_effect=[":1.1", "1" * 32, uid, pid]):
                    with self.assertRaisesRegex(RuntimeError, "root PID 1"):
                        provider.manager()
        with patch.object(provider, "_bus", side_effect=[":1.1", "1" * 32, 0, 1]):
            self.assertEqual(provider.manager(), ("1" * 32, ":1.1"))

    def recon_effective_properties(self, grant):
        spec = worker.reconciliation_launch_spec(grant)
        properties = {
            "User": "mgs", "Group": "mgs", "UMask": 0o77, "Delegate": False,
            "NoNewPrivileges": True, "ProtectControlGroups": True,
            "CapabilityBoundingSet": 0, "AmbientCapabilities": 0,
            "KillMode": "control-group", "Restart": "no", "PrivateTmp": True,
            "ProtectSystem": "strict", "ProtectHome": "yes", "Type": "oneshot",
            "PrivateUsers": False, "DynamicUser": False, "RootDirectory": "", "RootImage": "",
            "ExecStart": [[spec["start"][0], spec["start"], False]],
            "ExecStartPre": [[spec["preflight"][0], spec["preflight"], False]],
            "LoadCredential": [spec["credential"]], "ReadWritePaths": spec["writable"],
            "RestrictAddressFamilies": [True, ["AF_UNIX"]],
            "WorkingDirectory": "/opt/hws-recovery", "StandardInput": "null",
            "FileDescriptorStoreMax": 0,
        }
        for key in (
            "EnvironmentFiles", "Environment", "PassEnvironment", "LoadCredentialEncrypted",
            "SetCredential", "SetCredentialEncrypted", "ExecCondition", "ExecStartPost",
            "ExecStop", "ExecStopPost", "Sockets", "After", "Wants", "Requires",
            "Requisite", "BindsTo",
        ):
            properties[key] = []
        return properties

    def test_recon_effective_launch_policy_rejects_secrets_hooks_and_escape(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
        provider = worker.SystemdSupervisor()
        spec = worker.reconciliation_launch_spec(grant)
        properties = self.recon_effective_properties(grant)
        self.assertEqual(
            provider._policy(properties, grant.base, grant, spec["unit"])[1],
            grant.launch_digest,
        )
        changes = (
            {"Delegate": True}, {"ProtectControlGroups": False},
            {"CapabilityBoundingSet": 1}, {"AmbientCapabilities": True},
            {"ExecStartPost": [["/bin/true", ["/bin/true"], False]]},
            {"EnvironmentFiles": [["/etc/weathercam/dashboard.env", False]]},
            {"Environment": ["METEOBRIDGE_PASSWORD=fixture"]},
            {"RestrictAddressFamilies": [True, ["AF_UNIX", "AF_INET"]]},
            {"RestrictAddressFamilies": [False, ["AF_UNIX"]]},
            {"RestrictAddressFamilies": [1, ["AF_UNIX"]]},
            {"Requires": ["network-online.target"]},
            {"ReadWritePaths": [grant.base, str(worker.ENGINE_LOCK)]},
        )
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises(RuntimeError):
                    provider._policy({**properties, **change}, grant.base, grant, spec["unit"])
        execution = {
            **properties,
            "RemainAfterExit": True,
            "ReadWritePaths": [grant.base, str(worker.ENGINE_LOCK)],
            "EnvironmentFiles": [["/etc/weathercam/dashboard.env", False]],
            "LoadCredential": [[
                "stage8-authorisation",
                f"/etc/weathercam/stage8-clone-authorisation-{grant.execution_id}.conf",
            ]],
            "ExecStart": [[
                "/usr/bin/python3", [
                    "/usr/bin/python3", "-B",
                    "/opt/hws-recovery/sqlite_v3_recovery_stage8_service.py",
                    f"--rehearsal-base={grant.base}", f"--authorisation-id={grant.execution_id}",
                    f"--lock-path={grant.base}/stage8-execution.lock",
                ], False,
            ]],
            "ExecStartPre": [[
                "/usr/bin/python3", [
                    "/usr/bin/python3", "-B",
                    "/opt/hws-recovery/sqlite_v3_recovery_stage8_authorisation.py",
                    f"--authorisation-file=/etc/weathercam/stage8-clone-authorisation-{grant.execution_id}.conf",
                ], False,
            ]],
        }
        provider._policy(execution, grant.base, None, grant.worker_unit)
        execution["LoadCredential"] = [["stage8-authorisation", "/etc/weathercam/generic.conf"]]
        with self.assertRaisesRegex(RuntimeError, "launch policy"):
            provider._policy(execution, grant.base, None, grant.worker_unit)

    def test_recon_cgroup_reader_requires_v2_hierarchical_events_and_pinned_path(self):
        root = self.guard.root / "synthetic-cgroup"
        group = root / "system.slice" / "fixture.service"
        group.mkdir(parents=True, mode=0o700)
        self.identities.root_artifacts.update((self.guard.root, root, group.parent, group))
        events = group / "cgroup.events"
        events.write_text("populated 0\nfrozen 0\n")

        def fake_statfs(fd, buffer):
            self.assertEqual(os.fstat(fd).st_ino, os.stat(root).st_ino)
            ctypes.c_long.from_buffer(buffer._obj).value = 0x63677270
            return 0

        libc = SimpleNamespace(fstatfs=fake_statfs)
        with patch.object(worker, "CGROUP_ROOT", root), patch.object(ctypes, "CDLL", return_value=libc):
            provider = worker.SystemdSupervisor()
            identity, populated = provider._cgroup("/system.slice/fixture.service")
            self.assertEqual(identity, (group.stat().st_dev, group.stat().st_ino))
            self.assertEqual(populated, 0)
            events.write_text("populated 1\nfrozen 0\n")
            self.assertEqual(provider._cgroup("/system.slice/fixture.service")[1], 1)
            events.write_text("populated 0\npopulated 0\n")
            with self.assertRaises(RuntimeError):
                provider._cgroup("/system.slice/fixture.service")
            alias = root / "alias"
            alias.symlink_to(group)
            with self.assertRaises(OSError):
                provider._cgroup("/alias")

    def test_recon_supervisor_snapshot_rejects_manager_change_and_malformed_pid(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            grant = self.reconciliation_grant(lease)
        provider = worker.SystemdSupervisor()
        unit = worker.reconciliation_launch_spec(grant)["unit"]
        properties = {
            **self.recon_effective_properties(grant),
            "InvocationID": list(bytes.fromhex("12345678123442348234123456781234")),
            "ControlGroup": "/system.slice/" + unit,
            "MainPID": 1234, "ControlPID": 0, "ActiveState": "activating", "SubState": "start",
        }
        with (
            patch.object(provider, "boot_id", return_value=grant.grant_boot_id),
            patch.object(provider, "_properties", return_value=properties),
            patch.object(provider, "_cgroup", return_value=((71, 72), 1)),
            patch.object(provider, "manager", return_value=("1" * 32, ":1.1")) as manager,
        ):
            state = provider.snapshot(unit, base=grant.base, grant=grant)
            self.assertEqual(state.invocation_id, "12345678-1234-4234-8234-123456781234")
            manager.side_effect = [("1" * 32, ":1.1"), ("1" * 32, ":1.2")]
            with self.assertRaisesRegex(RuntimeError, "Manager or boot changed"):
                provider.snapshot(unit, base=grant.base, grant=grant)
            manager.side_effect = None
            properties["MainPID"] = False
            with self.assertRaisesRegex(RuntimeError, "process state"):
                provider.snapshot(unit, base=grant.base, grant=grant)
        with (
            patch.object(provider, "snapshot", return_value=state),
            patch.object(Path, "read_text", return_value="0::" + state.cgroup + "\n"),
            patch.object(worker.os, "getpid", return_value=1234),
            patch.dict(os.environ, {
                "INVOCATION_ID": state.invocation_id.replace("-", ""),
                "CREDENTIALS_DIRECTORY": str(self.guard.root / "credentials"),
            }, clear=True),
        ):
            self.assertEqual(provider.self_snapshot(unit, base=grant.base, grant=grant), state)
            os.environ["HWS_METEOBRIDGE_PASSWORD"] = "fixture"
            with self.assertRaisesRegex(RuntimeError, "environment"):
                provider.self_snapshot(unit, base=grant.base, grant=grant)

    def test_recon_native_fence_requires_exact_grant_absence_and_no_target_jobs(self):
        with execution_lock(self.config.lock) as lease:
            self.prepare_interrupted_worker(lease)
            run = verification.assess_reconciliation(
                self.config, lease, self.config.lock,
            )["run"]
        root = self.guard.root / "revoked-execution-grants"
        root.mkdir(mode=0o700)
        self.identities.root_artifacts.update((self.guard.root, root))
        provider = worker.SystemdSupervisor()
        with (
            patch.object(worker, "EXECUTION_GRANTS", root),
            patch.object(provider, "manager", return_value=("1" * 32, ":1.1")),
            patch.object(provider, "_manager_call", return_value=[]) as query,
        ):
            self.assertEqual(provider.activation_fence(run), ("1" * 32, ":1.1"))
            grant_path = root / f"stage8-clone-authorisation-{run.execution_id}.conf"
            grant_path.touch(mode=0o600)
            with self.assertRaisesRegex(RuntimeError, "has not been revoked"):
                provider.activation_fence(run)
            grant_path.unlink()
            query.return_value = [[
                7, run.worker_unit, "start", "waiting",
                "/org/freedesktop/systemd1/job/7", "/org/freedesktop/systemd1/unit/fixture",
            ]]
            with self.assertRaisesRegex(RuntimeError, "queued/control job"):
                provider.activation_fence(run)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Stage8SafetyTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
