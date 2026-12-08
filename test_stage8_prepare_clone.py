#!/usr/bin/env python3
"""Disposable fixture-only tests for the Stage 8 clone preparation utility.

Run directly with python3 -B. All databases live under one temp directory;
sockets and subprocesses are blocked.
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

ROOT = None


def audit(event, args):
    if event == "sqlite3.connect":
        name = os.fsdecode(args[0])
        path = unquote(urlsplit(name).path) if name.startswith("file:") else name
        Path(path).resolve().relative_to(ROOT)
    elif event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn")) or event in (
        "os.system", "os.fork", "os.forkpty", "os.kill", "os.killpg",
    ):
        raise AssertionError(f"Prohibited operation: {event}")
    elif event == "open":
        path, mode, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            if not isinstance(path, int):
                # The utility's O_EXCL reservations use a pinned directory fd.
                if Path(path).is_absolute():
                    Path(path).resolve().relative_to(ROOT)
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate"):
        path = args[0]
        dir_fd = args[-1] if event in ("os.remove", "os.rmdir", "os.mkdir") else None
        if isinstance(dir_fd, int) and dir_fd >= 0:
            path = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / path
        if not isinstance(path, int):
            Path(path).resolve().relative_to(ROOT)
    elif event in ("os.rename", "os.link", "os.symlink"):
        for path in args[:2]:
            Path(path).resolve().relative_to(ROOT)


def make_weather(path, latest_batch, missing=(None,), hour=1796266800):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE source_system(id INTEGER PRIMARY KEY,code TEXT);
            CREATE TABLE import_batch(id INTEGER PRIMARY KEY,source_system_id INTEGER);
            CREATE TABLE sensor(id INTEGER PRIMARY KEY,station_id INTEGER,code TEXT);
            CREATE TABLE sensor_observation(
                sensor_id INTEGER,timestamp_utc INTEGER,
                source_resolution_minutes INTEGER,import_batch_id INTEGER);
            INSERT INTO source_system VALUES(1,'METEOBRIDGE_LIVE');
            INSERT INTO sensor VALUES(7,0,'th0temp');
        """)
        db.executemany("INSERT INTO import_batch VALUES(?,1)", [(i,) for i in range(1, latest_batch + 1)])
        db.executemany(
            "INSERT INTO sensor_observation VALUES(7,?,1,1)",
            [(t,) for t in range(hour, hour + 3600, 60) if t not in missing],
        )


class PrepareCloneTests(unittest.TestCase):
    def setUp(self):
        self.parent = Path(tempfile.mkdtemp(prefix="hws-stage8-tests-", dir=ROOT))
        self.source = self.parent / "source.db"
        self.base = self.parent / "clone"

    def prepare(self):
        return util.prepare(
            self.source, self.base, allowed_parent=self.parent, fixture_only=True,
        )

    def make_source(self):
        make_weather(self.source, 5, missing=(util.MISSING_TS,))

    def test_prepares_consistent_clone_with_dynamic_batch(self):
        for latest in (4321, 9):
            self.base = self.parent / f"clone{latest}"
            self.source.unlink(missing_ok=True)
            make_weather(self.source, latest, missing=(util.MISSING_TS,))
            before = self.source.read_bytes()
            info = self.prepare()
            self.assertEqual(info["starting_batch"], latest)
            self.assertEqual(self.source.read_bytes(), before)
            with sqlite3.connect(self.base / "checkpoints.db") as db:
                self.assertEqual(
                    db.execute("""SELECT c.station_id,c.sensor_code,c.hour_utc,c.status,
                        c.remaining_missing,a.status,a.starting_batch_id
                        FROM recovery_checkpoint c JOIN recovery_attempt a
                        ON a.checkpoint_id=c.id WHERE c.id=1 AND a.id=1""").fetchone(),
                    (0, "th0temp", 1796266800, "RUNNING", 1, "STARTED", latest),
                )
                self.assertEqual(
                    db.execute("SELECT timestamp_utc FROM recovery_attempt_missing_snapshot").fetchall(),
                    [(util.MISSING_TS,)],
                )
            self.assertEqual(oct(os.stat(self.base).st_mode & 0o777), "0o700")
            self.assertEqual(
                {p.name for p in self.base.iterdir()}, {"weather.db", "checkpoints.db"},
            )

    def test_rejects_wrong_missing_count_and_cleans_up(self):
        make_weather(self.source, 5, missing=(util.MISSING_TS, util.MISSING_TS + 60))
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertFalse(self.base.exists())

    def test_rejects_existing_directory_and_unapproved_parent(self):
        self.make_source()
        self.base.mkdir()
        evidence = self.base / "weather.db"
        evidence.write_bytes(b"existing evidence")
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertEqual(evidence.read_bytes(), b"existing evidence")
        with self.assertRaises(RuntimeError):
            util.prepare(self.source, self.parent / "other")

    def test_rejects_production_and_preserved_paths(self):
        make_weather(self.source, 5, missing=(util.MISSING_TS,))
        for bad in (
            "/mnt/weathercam/data/new-clone",
            "/mnt/weathercam/meteobridge-analysis/hws-stage8-production-clone-20261207T162932Z",
        ):
            with self.assertRaises(RuntimeError):
                util.prepare(self.source, bad)

    def test_invalid_source_identity_without_fixture_override(self):
        self.make_source()
        with patch.object(util, "_backup") as backup:
            with self.assertRaisesRegex(RuntimeError, "Exact approved production source"):
                util.prepare(self.source, self.base)
            backup.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_fixture_override_rejects_nonisolated_parent(self):
        self.make_source()
        with self.assertRaisesRegex(RuntimeError, "isolated private"):
            util.prepare(
                self.source, self.base, allowed_parent=ROOT, fixture_only=True,
            )
        self.assertFalse(self.base.exists())

    def test_symlink_source_rejected(self):
        self.make_source()
        real_source = self.parent / "real.db"
        self.source.rename(real_source)
        self.source.symlink_to(real_source)
        with self.assertRaisesRegex(RuntimeError, "Symbolic-link source"):
            self.prepare()
        self.assertFalse(self.base.exists())

    def test_symlink_source_parent_rejected(self):
        self.make_source()
        alias = self.parent / "alias"
        alias.symlink_to(self.parent, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "Symbolic-link source"):
            util.prepare(alias / "source.db", self.base, fixture_only=True)
        self.assertFalse(self.base.exists())

    def test_preserved_and_interrupted_sources_rejected(self):
        for name in (
            "hws-stage8-production-clone-20261207T162932Z",
            "hws-stage8-production-clone-20261208T084117Z",
            "hws-stage8-production-clone-20261208-interrupted",
        ):
            preserved = self.parent / name
            preserved.mkdir()
            self.source = preserved / "weather.db"
            self.make_source()
            before = self.source.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "Preserved or interrupted"):
                self.prepare()
            self.assertEqual(self.source.read_bytes(), before)
            self.assertFalse(self.base.exists())

    def test_preserved_source_inode_alias_rejected(self):
        self.make_source()
        with patch.object(util, "PRESERVED_BASES", (self.parent,)):
            self.source.rename(self.parent / "weather.db")
            self.source = self.parent / "weather.db"
            with self.assertRaisesRegex(RuntimeError, "Preserved Stage 8 source identity"):
                self.prepare()
        self.assertFalse(self.base.exists())

    def test_hardlinked_source_rejected(self):
        self.make_source()
        os.link(self.source, self.parent / "alias.db")
        with self.assertRaisesRegex(RuntimeError, "non-hard-linked"):
            self.prepare()
        self.assertFalse(self.base.exists())

    def test_source_is_only_opened_readonly(self):
        self.make_source()
        connect = sqlite3.connect
        modes = []

        def guarded_connect(database, *args, **kwargs):
            name = os.fsdecode(database)
            path = unquote(urlsplit(name).path) if name.startswith("file:") else name
            if Path(path) == self.source:
                modes.append(name)
                self.assertEqual(name, f"{self.source.as_uri()}?mode=ro")
                self.assertTrue(kwargs.get("uri"))
            return connect(database, *args, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=guarded_connect):
            self.prepare()
        self.assertEqual(len(modes), 1)

    def test_prepares_from_live_wal_fixture_without_writing_source(self):
        self.make_source()
        db = sqlite3.connect(self.source)
        try:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            db.execute("INSERT INTO import_batch VALUES(6,1)")
            db.commit()
            paths = [self.source, Path(str(self.source) + "-wal")]
            before = {path: path.read_bytes() for path in paths}
            info = self.prepare()
            self.assertEqual(info["starting_batch"], 6)
            self.assertEqual({path: path.read_bytes() for path in paths}, before)
            with sqlite3.connect(self.base / "weather.db") as clone:
                self.assertEqual(clone.execute("SELECT MAX(id) FROM import_batch").fetchone(), (6,))
        finally:
            db.close()

    def test_exact_approved_source_path_with_fixture_pins(self):
        self.make_source()
        with (
            patch.object(util, "PRODUCTION_WEATHER", self.source),
            patch.object(util, "ANALYSIS_ROOT", self.parent),
        ):
            info = util.prepare(self.source, self.base, allowed_parent=self.parent)
        self.assertEqual(info["starting_batch"], 5)

    def test_source_identity_changes_before_backup(self):
        self.make_source()
        readonly = util._readonly

        def replacing_open(path):
            db = readonly(path)
            if path == self.source:
                self.source.rename(self.parent / "original.db")
                self.make_source()
            return db

        with patch.object(util, "_readonly", side_effect=replacing_open):
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                self.prepare()
        self.assertFalse(self.base.exists())

    def test_source_identity_changes_during_backup(self):
        self.make_source()
        readonly = util._readonly

        class ChangingSource:
            def __init__(inner, db):
                inner.db = db

            def backup(inner, destination):
                inner.db.backup(destination)
                self.source.rename(self.parent / "original.db")
                self.make_source()

            def close(inner):
                inner.db.close()

        with patch.object(
            util, "_readonly", side_effect=lambda path: ChangingSource(readonly(path)),
        ):
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                self.prepare()
        self.assertFalse(self.base.exists())
        self.assertTrue(self.source.exists())
        self.assertTrue((self.parent / "original.db").exists())

    def test_sqlite_backup_failure_cleans_owned_files(self):
        self.make_source()
        before = self.source.read_bytes()
        readonly = util._readonly

        class FailingSource:
            def __init__(inner, db):
                inner.db = db

            def backup(inner, destination):
                raise sqlite3.OperationalError("fixture backup failure")

            def close(inner):
                inner.db.close()

        with patch.object(
            util, "_readonly", side_effect=lambda path: FailingSource(readonly(path)),
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, "fixture backup failure"):
                self.prepare()
        self.assertFalse(self.base.exists())
        self.assertEqual(self.source.read_bytes(), before)

    def test_cleanup_removes_owned_sqlite_sidecars(self):
        self.make_source()

        def failing_backup(source, destination, identity):
            for name in ("weather.db", "checkpoints.db"):
                for suffix in ("-wal", "-shm", "-journal"):
                    (self.base / (name + suffix)).write_bytes(b"fixture sidecar")
            raise sqlite3.OperationalError("sidecar failure")

        with patch.object(util, "_backup", side_effect=failing_backup):
            with self.assertRaisesRegex(sqlite3.OperationalError, "sidecar failure"):
                self.prepare()
        self.assertFalse(self.base.exists())

    def test_cleanup_preserves_unknown_files_and_evidence(self):
        self.make_source()

        def failing_backup(*args):
            (self.base / "unrelated.txt").write_bytes(b"keep")
            raise sqlite3.OperationalError("fixture failure")

        with patch.object(util, "_backup", side_effect=failing_backup):
            with self.assertRaisesRegex(RuntimeError, "evidence retained") as caught:
                self.prepare()
        self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        self.assertEqual((self.base / "unrelated.txt").read_bytes(), b"keep")
        self.assertTrue((self.base / "weather.db").exists())

    def test_cleanup_preserves_replaced_sidecar(self):
        self.make_source()

        def failing_backup(*args):
            sidecar = self.base / "weather.db-wal"
            sidecar.unlink()
            sidecar.write_bytes(b"replacement evidence")
            raise sqlite3.OperationalError("fixture failure")

        with patch.object(util, "_backup", side_effect=failing_backup):
            with self.assertRaisesRegex(RuntimeError, "identity changed.*evidence retained"):
                self.prepare()
        self.assertEqual(
            (self.base / "weather.db-wal").read_bytes(), b"replacement evidence",
        )
        self.assertTrue((self.base / "weather.db").exists())

    def test_cleanup_does_not_follow_sidecar_symlink(self):
        self.make_source()
        evidence = self.parent / "evidence"
        evidence.write_bytes(b"keep")

        def failing_backup(*args):
            sidecar = self.base / "weather.db-shm"
            sidecar.unlink()
            sidecar.symlink_to(evidence)
            raise sqlite3.OperationalError("fixture failure")

        with patch.object(util, "_backup", side_effect=failing_backup):
            with self.assertRaisesRegex(RuntimeError, "evidence retained"):
                self.prepare()
        self.assertTrue((self.base / "weather.db-shm").is_symlink())
        self.assertEqual(evidence.read_bytes(), b"keep")

    def test_cleanup_io_failure_preserves_original_error(self):
        self.make_source()
        with (
            patch.object(util, "_backup", side_effect=sqlite3.OperationalError("backup failed")),
            patch.object(util.os, "unlink", side_effect=PermissionError("fixture denied")),
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture denied.*evidence retained") as caught:
                self.prepare()
        self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        self.assertTrue((self.base / "weather.db").exists())

    def test_cleanup_does_not_follow_replaced_directory(self):
        self.make_source()
        original = self.parent / "original-preparation"

        def failing_backup(*args):
            self.base.rename(original)
            self.base.mkdir()
            (self.base / "weather.db").write_bytes(b"unrelated database")
            raise sqlite3.OperationalError("fixture failure")

        with patch.object(util, "_backup", side_effect=failing_backup):
            with self.assertRaisesRegex(RuntimeError, "directory identity changed.*evidence retained"):
                self.prepare()
        self.assertEqual((self.base / "weather.db").read_bytes(), b"unrelated database")
        self.assertTrue((original / "weather.db").exists())


def main():
    global ROOT, util
    with tempfile.TemporaryDirectory(prefix="hws-stage8-prep-") as tmp:
        ROOT = Path(tmp).resolve()
        sys.addaudithook(audit)
        import sqlite_v3_recovery_prepare_stage8_clone as util
        result = unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(PrepareCloneTests)
        )
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
