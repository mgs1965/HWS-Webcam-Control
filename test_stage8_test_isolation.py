"""Stage A helper regressions: no recovery imports or live-system probes."""

import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from hws_stage8_test_safety import FixtureGuard, IsolationViolation


_PROBING_EXTERNAL_EFFECTS = False


def _probe_backstop(event, args):
    if _PROBING_EXTERNAL_EFFECTS and (
        event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn"))
        or event in {
            "os.system", "os.fork", "os.forkpty", "os.kill", "os.killpg",
            "os.posix_spawn", "os.posix_spawnp",
        }
    ):
        raise RuntimeError("Independent probe backstop: helper failed to reject effect")


sys.addaudithook(_probe_backstop)


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.sentinel = tempfile.TemporaryDirectory(
            prefix="hws-stage8-stage-a-sentinel-", dir="/tmp",
        )
        self.addCleanup(self.sentinel.cleanup)
        self.outside = Path(self.sentinel.name)
        self.marker = self.outside / "keep.txt"
        self.marker.write_bytes(b"untouched")
        self.directory_fd = os.open(self.outside, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.directory_fd)
        self.file_fd = os.open(self.marker, os.O_RDWR)
        self.addCleanup(os.close, self.file_fd)

    def assert_rejected(self, guard, operation):
        before = len(guard.blocked)
        with self.assertRaises(IsolationViolation):
            operation()
        self.assertGreater(len(guard.blocked), before)

    def assert_sentinel_unchanged(self):
        self.assertEqual(self.marker.read_bytes(), b"untouched")
        self.assertEqual({path.name for path in self.outside.iterdir()}, {"keep.txt"})

    def test_disposable_sqlite_uri_backup_and_cleanup(self):
        with FixtureGuard() as guard:
            root = guard.root
            self.assertEqual(root.parent, Path("/tmp"))
            self.assertEqual(root.stat().st_uid, os.getuid())
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            source = sqlite3.connect(root / "source.db")
            source.execute("CREATE TABLE sample(value)")
            source.execute("INSERT INTO sample VALUES(42)")
            source.commit()
            target = sqlite3.connect((root / "target.db").as_uri() + "?mode=rwc", uri=True)
            source.backup(target)
            self.assertEqual(target.execute("SELECT value FROM sample").fetchone(), (42,))
            self.assertEqual(len(guard.database_opens), 2)
        self.assertFalse(root.exists())
        with self.assertRaises(sqlite3.ProgrammingError):
            source.execute("SELECT 1")
        guard.close()

    def test_external_sqlite_paths_and_uris_rejected_before_creation(self):
        missing = self.outside / "not-created.db"
        with FixtureGuard() as guard:
            for name in (
                str(missing), missing.as_uri() + "?mode=ro",
                os.path.relpath(missing, Path.cwd()),
            ):
                with self.subTest(database=name):
                    self.assert_rejected(
                        guard, lambda: sqlite3.connect(name, uri=name.startswith("file:")),
                    )
        self.assert_sentinel_unchanged()

    def test_external_reads_writes_and_descriptor_reads_rejected(self):
        with FixtureGuard() as guard:
            for operation in (
                lambda: self.marker.read_bytes(),
                lambda: self.marker.write_bytes(b"changed"),
                lambda: open(os.path.relpath(self.marker, Path.cwd()), "rb"),
                lambda: os.read(self.file_fd, 1),
                lambda: os.write(self.file_fd, b"changed"),
                lambda: os.fdopen(self.file_fd, "rb", closefd=False),
                lambda: os.ftruncate(self.file_fd, 0),
                lambda: os.fchmod(self.file_fd, 0o777),
            ):
                with self.subTest(operation=operation):
                    self.assert_rejected(guard, operation)
        self.assert_sentinel_unchanged()

    def test_dir_fd_open_unlink_rename_and_link_respect_containment(self):
        with FixtureGuard() as guard:
            local_fd = os.open(guard.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fd = os.open("local.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=local_fd)
                os.write(fd, b"fixture")
                os.close(fd)
                self.assertEqual((guard.root / "local.txt").read_bytes(), b"fixture")
                for operation in (
                    lambda: os.open("keep.txt", os.O_RDONLY, dir_fd=self.directory_fd),
                    lambda: os.open("new.txt", os.O_CREAT | os.O_WRONLY, dir_fd=self.directory_fd),
                    lambda: os.unlink("keep.txt", dir_fd=self.directory_fd),
                    lambda: os.rename("local.txt", "moved.txt", src_dir_fd=local_fd, dst_dir_fd=self.directory_fd),
                    lambda: os.link("keep.txt", "linked.txt", src_dir_fd=self.directory_fd, dst_dir_fd=local_fd),
                    lambda: os.mkdir("child", dir_fd=self.directory_fd),
                ):
                    with self.subTest(operation=operation):
                        self.assert_rejected(guard, operation)
                os.rename("local.txt", "renamed.txt", src_dir_fd=local_fd, dst_dir_fd=local_fd)
                os.unlink("renamed.txt", dir_fd=local_fd)
            finally:
                os.close(local_fd)
        self.assert_sentinel_unchanged()

    def test_symlink_escape_and_read_only_source_write_rejected(self):
        source = self.outside / "source"
        source.mkdir()
        (source / "source.txt").write_bytes(b"source")
        (source / "escape.txt").symlink_to(self.marker)
        with FixtureGuard(read_roots=(source,)) as guard:
            self.assertEqual((source / "source.txt").read_bytes(), b"source")
            self.assert_rejected(guard, lambda: (source / "source.txt").write_bytes(b"changed"))
            self.assert_rejected(guard, lambda: (source / "escape.txt").read_bytes())
            self.assert_rejected(guard, lambda: (guard.root / "escape").symlink_to(self.outside))
        self.assertEqual(self.marker.read_bytes(), b"untouched")
        self.assertEqual((source / "source.txt").read_bytes(), b"source")

    def test_inside_symlinks_and_links_remain_real_for_identity_tests(self):
        with FixtureGuard() as guard:
            original = guard.root / "original.txt"
            original.write_bytes(b"fixture")
            alias = guard.root / "alias.txt"
            alias.symlink_to(original)
            self.assertEqual(alias.read_bytes(), b"fixture")
            alias.unlink()
            os.link(original, alias)
            self.assertEqual(original.stat().st_nlink, 2)
            alias.unlink()

    def test_attach_vacuum_and_authorizer_replacement_rejected(self):
        with FixtureGuard() as guard:
            connection = sqlite3.connect(guard.root / "fixture.db")
            for sql in (
                f"ATTACH DATABASE '{self.outside / 'attach.db'}' AS external",
                f"VACUUM INTO '{self.outside / 'vacuum.db'}'",
            ):
                with self.subTest(sql=sql):
                    before = len(guard.blocked)
                    with self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized|authorization denied"):
                        connection.execute(sql)
                    self.assertIn("sqlite.authorizer", guard.blocked[before:])
            self.assert_rejected(guard, lambda: connection.set_authorizer(None))
            self.assert_rejected(guard, lambda: connection.enable_load_extension(True))
        self.assert_sentinel_unchanged()

    def test_custom_factories_and_unmanaged_connections_are_rejected(self):
        with FixtureGuard() as guard:
            self.assert_rejected(
                guard, lambda: sqlite3.connect(guard.root / "factory.db", factory=sqlite3.Connection),
            )
            self.assert_rejected(
                guard, lambda: sqlite3.Connection(guard.root / "unmanaged.db"),
            )
            with self.assertRaises(sqlite3.OperationalError):
                sqlite3.connect(guard.root / "missing-parent" / "unopened.db")
            self.assertEqual(guard.connections, [])
        self.assert_sentinel_unchanged()

    def test_network_process_service_and_signal_calls_rejected(self):
        with patch(__name__ + "._PROBING_EXTERNAL_EFFECTS", True), FixtureGuard() as guard:
            for operation in (
                lambda: socket.socket(),
                lambda: socket.getaddrinfo("stage-a.invalid", 80),
                lambda: subprocess.Popen(["/definitely-not-a-stage-a-program"]),
                lambda: os.system("this-command-must-never-run"),
                lambda: os.kill(os.getpid(), 0),
            ):
                with self.subTest(operation=operation):
                    self.assert_rejected(guard, operation)
            self.assert_rejected(
                guard, lambda: sys.audit("subprocess.Popen", "systemctl", ["systemctl", "start", "unused"], None, None),
            )
            self.assert_rejected(
                guard, lambda: sys.audit("exec", compile("", "recover_live_meteobridge_minutes_v2.py", "exec")),
            )

    def test_guard_applies_in_another_thread(self):
        outcomes = []
        with FixtureGuard() as guard:
            def attempt():
                try:
                    self.marker.read_bytes()
                except IsolationViolation:
                    outcomes.append("blocked")
            thread = threading.Thread(target=attempt)
            thread.start()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcomes, ["blocked"])
            self.assertIn("filesystem.read", guard.blocked)
        self.assert_sentinel_unchanged()

    def test_protected_paths_rejected_without_stat_or_open(self):
        import hws_stage8_test_safety as safety
        real_lstat = safety._LSTAT
        inspected = []

        def observe(path, *args, **kwargs):
            inspected.append(os.fsdecode(path))
            return real_lstat(path, *args, **kwargs)

        with FixtureGuard() as guard, patch.object(safety, "_LSTAT", observe):
            for name in (
                "/mnt/weathercam/data/never-open-stage-a.db",
                "/mnt/weathercam/meteobridge-analysis/never-open-stage-a/weather.db",
                "/etc/weathercam/never-read-stage-a.conf",
                "/run/credentials/never-read-stage-a/credential",
            ):
                self.assert_rejected(guard, lambda: Path(name).read_bytes())
            self.assertFalse(any(
                path.startswith(("/mnt/weathercam/data", "/mnt/weathercam/meteobridge-analysis", "/etc/weathercam", "/run/credentials"))
                for path in inspected
            ))

    def test_mocked_path_methods_do_not_bypass_guard(self):
        with FixtureGuard() as guard:
            with patch.object(Path, "resolve", return_value=guard.root):
                self.assert_rejected(guard, lambda: self.marker.read_bytes())
        self.assert_sentinel_unchanged()

    def test_exception_cleanup_restores_environment_and_wrapped_apis(self):
        original_open, original_read, original_write = os.open, os.read, os.write
        original_connect = sqlite3.connect
        original_tempdir, original_bytecode = tempfile.tempdir, sys.dont_write_bytecode
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": "/not-a-real-credential-source", "HWS_METEOBRIDGE_PASSWORD": "fixture-only"}):
            environment = dict(os.environ)
            with self.assertRaisesRegex(RuntimeError, "injected setup failure"):
                with FixtureGuard() as guard:
                    root = guard.root
                    self.assertNotIn("CREDENTIALS_DIRECTORY", os.environ)
                    self.assertNotIn("HWS_METEOBRIDGE_PASSWORD", os.environ)
                    sqlite3.connect(root / "setup.db")
                    os.environ["HWS_STAGE_A_TEMPORARY"] = "fixture"
                    raise RuntimeError("injected setup failure")
            self.assertEqual(dict(os.environ), environment)
        self.assertFalse(root.exists())
        self.assertIs(os.open, original_open)
        self.assertIs(os.read, original_read)
        self.assertIs(os.write, original_write)
        self.assertIs(sqlite3.connect, original_connect)
        self.assertEqual(tempfile.tempdir, original_tempdir)
        self.assertEqual(sys.dont_write_bytecode, original_bytecode)
        self.assert_sentinel_unchanged()

    def test_consecutive_guards_and_unrelated_io_do_not_leak_state(self):
        for _ in range(2):
            with FixtureGuard() as guard:
                root = guard.root
                (root / "local.txt").write_bytes(b"fixture")
                self.assert_rejected(guard, lambda: self.marker.read_bytes())
                with self.assertRaisesRegex(RuntimeError, "Nested"):
                    FixtureGuard().__enter__()
            self.assertFalse(root.exists())
            self.assertEqual(self.marker.read_bytes(), b"untouched")
            (self.outside / "after.txt").write_bytes(b"ordinary test")
            (self.outside / "after.txt").unlink()
            self.assertIsNone(sys.audit("socket.__new__", None, 2, 1, 0))
        self.assert_sentinel_unchanged()

    def test_guard_entry_failure_removes_fixture_without_leaking_state(self):
        import hws_stage8_test_safety as safety
        environment = dict(os.environ)
        original_open, original_connect = os.open, sqlite3.connect
        guard = FixtureGuard()
        with patch.object(safety, "_OPEN", side_effect=OSError("injected fixture open failure")):
            with self.assertRaisesRegex(OSError, "injected fixture open failure"):
                guard.__enter__()
        self.assertFalse(guard.root.exists())
        self.assertIsNone(safety._ACTIVE)
        self.assertIs(os.open, original_open)
        self.assertIs(sqlite3.connect, original_connect)
        self.assertEqual(dict(os.environ), environment)
        with FixtureGuard() as following:
            (following.root / "next.txt").write_bytes(b"fixture")
        self.assert_sentinel_unchanged()

    def test_cleanup_failure_is_reported_and_restores_guard_state(self):
        import hws_stage8_test_safety as safety
        environment = dict(os.environ)
        original_open, original_connect = os.open, sqlite3.connect
        guard = FixtureGuard().__enter__()
        connection = sqlite3.connect(guard.root / "cleanup.db")
        try:
            with patch.object(guard._temporary, "cleanup", side_effect=OSError("injected cleanup failure")):
                with self.assertRaisesRegex(OSError, "injected cleanup failure"):
                    guard.close()
            self.assertIsNone(safety._ACTIVE)
            self.assertIs(os.open, original_open)
            self.assertIs(sqlite3.connect, original_connect)
            self.assertEqual(dict(os.environ), environment)
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        finally:
            guard._temporary.cleanup()
        self.assertFalse(guard.root.exists())
        self.assert_sentinel_unchanged()

    def test_source_roots_cannot_allow_the_whole_filesystem(self):
        for root in (Path("/"), Path("/tmp"), Path("/mnt/weathercam")):
            with self.subTest(root=root):
                with self.assertRaises(ValueError):
                    FixtureGuard(read_roots=(root,)).__enter__()


if __name__ == "__main__":
    unittest.main()
