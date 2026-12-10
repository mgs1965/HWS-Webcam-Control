#!/usr/bin/env python3
"""Fixture-only tests for the Stage 8 installer (temporary directories only)."""

import hashlib
import os
from pathlib import Path
import tempfile
import unittest

import sqlite_v3_recovery_stage8_installer as inst

UID, GID = os.getuid(), os.getgid()
CLONE_LOCK = "sqlite_v3_recovery_stage7_lock.py"
STAGED = (
    [f"s8_{i:02d}.py" for i in range(9)] + [CLONE_LOCK]
    + [f"s8_{i:02d}.py" for i in range(9, 14)] + [inst.UNIT_SOURCE]
)
ROLLBACK = STAGED[:10]
PRESERVED = [
    "sqlite_v3_recovery_production_lock.py",
] + [f"keep_{i:02d}.py" for i in range(27)]


def h(data):
    return hashlib.sha256(data).hexdigest()


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.src, self.stage, self.rb = root / "src", root / "stage", root / "rb"
        self.py, self.unit = root / "py", root / "unit"
        for d in (self.src, self.stage, self.rb, self.py, self.unit):
            d.mkdir()
        new = {n: f"new {n}".encode() for n in STAGED}
        old = {n: f"old {n}".encode() for n in ROLLBACK}
        for n, data in new.items():
            (self.stage / n).write_bytes(data)
        for n, data in old.items():
            (self.rb / n).write_bytes(data)
            inst.dest_path(n, self.py, self.unit).write_bytes(data)
        self.keep = {}
        for n in PRESERVED:
            data = f"keep {n}".encode()
            self.keep[n] = data
            p = self.py / n
            p.write_bytes(data)
            p.chmod(0o644)
        self.legacy = self.unit / inst.UNIT_SOURCE
        self.legacy.write_bytes(b"legacy")
        lines = ["STAGE 8 DEPLOYMENT INVENTORY", "", "STAGED FILES"]
        lines += [f"{n} {h(new[n])}" for n in STAGED]
        lines += ["", "ROLLBACK FILES"] + [f"{n} {h(old[n])}" for n in ROLLBACK]
        (self.src / inst.INVENTORY).write_text("\n".join(lines) + "\n")
        (self.src / inst.MANIFEST).write_text("# c\n" + "\n".join(STAGED + PRESERVED) + "\n")
        self.new, self.old = new, old

    def run_install(self, apply=True):
        return inst.install(self.src, self.stage, self.rb, self.py, self.unit,
                            UID, GID, apply)

    def snapshot(self):
        return {p: p.read_bytes() for d in (self.py, self.unit) for p in d.iterdir()}

    def test_dry_run_writes_nothing(self):
        before = self.snapshot()
        self.assertFalse(self.run_install(apply=False)["applied"])
        self.assertEqual(before, self.snapshot())

    def test_install_verifies_44_and_preserves(self):
        self.assertEqual(self.run_install()["verified"], 44)
        for n in STAGED:
            p = inst.dest_path(n, self.py, self.unit)
            self.assertEqual(p.read_bytes(), self.new[n])
            self.assertEqual(p.stat().st_mode & 0o777, 0o644)
        self.assertTrue((self.unit / inst.UNIT_TARGET_NAME).exists())
        self.assertEqual(self.legacy.read_bytes(), b"legacy")
        for n in PRESERVED:
            self.assertEqual((self.py / n).read_bytes(), self.keep[n])
        self.assertFalse([p for p in self.py.iterdir() if ".installing." in p.name])

    def test_changed_staged_file_rejected(self):
        (self.stage / STAGED[3]).write_bytes(b"tampered")
        before = self.snapshot()
        with self.assertRaises(inst.InstallError):
            self.run_install()
        self.assertEqual(before, self.snapshot())

    def test_missing_staged_file_rejected(self):
        (self.stage / STAGED[0]).unlink()
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_symlink_and_hardlink_rejected(self):
        victim = self.stage / STAGED[2]
        data = victim.read_bytes()
        victim.unlink()
        (self.src / "real").write_bytes(data)
        victim.symlink_to(self.src / "real")
        with self.assertRaises(inst.InstallError):
            self.run_install()
        victim.unlink()
        os.link(self.src / "real", victim)
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_deployed_differs_from_rollback_rejected(self):
        inst.dest_path(ROLLBACK[1], self.py, self.unit).write_bytes(b"drift")
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_changed_rollback_copy_rejected(self):
        (self.rb / ROLLBACK[0]).write_bytes(b"bad")
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_existing_new_target_rejected(self):
        (self.unit / inst.UNIT_TARGET_NAME).write_bytes(b"x")
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_preserved_wrong_mode_or_missing_rejected(self):
        (self.py / PRESERVED[0]).chmod(0o664)
        with self.assertRaises(inst.InstallError):
            self.run_install()
        (self.py / PRESERVED[0]).chmod(0o644)
        (self.py / PRESERVED[1]).unlink()
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_failure_mid_install_rolls_back(self):
        real = inst.atomic_install
        calls = []

        def flaky(*args, **kw):
            calls.append(1)
            if len(calls) == 12:
                self.assertEqual((self.py / CLONE_LOCK).read_bytes(), self.new[CLONE_LOCK])
                raise OSError("injected")
            return real(*args, **kw)

        before = self.snapshot()
        inst.atomic_install = flaky
        try:
            with self.assertRaises(inst.InstallError):
                self.run_install()
        finally:
            inst.atomic_install = real
        self.assertEqual(before, self.snapshot())

    def test_fsync_failure_after_replace_rolls_back_everything(self):
        real = inst._fsync_dir
        calls = []

        def failing(directory):
            calls.append(directory)
            if len(calls) == 12:  # after os.replace of a new file
                raise OSError("injected fsync failure")
            return real(directory)

        before = self.snapshot()
        inst._fsync_dir = failing
        try:
            with self.assertRaises(inst.InstallError):
                self.run_install()
        finally:
            inst._fsync_dir = real
        self.assertGreaterEqual(len(calls), 12)
        self.assertEqual(before, self.snapshot())
        for n in ROLLBACK:
            self.assertEqual(inst.dest_path(n, self.py, self.unit).read_bytes(), self.old[n])
        for n in (name for name in STAGED if name not in ROLLBACK):
            self.assertFalse(inst.dest_path(n, self.py, self.unit).exists())

    def test_rollback_never_deletes_foreign_new_target(self):
        plan = inst.build_plan(self.stage, self.rb, self.src / inst.INVENTORY,
                               self.src / inst.MANIFEST)
        target = inst.dest_path(STAGED[10], self.py, self.unit)
        target.write_bytes(b"pre-existing")
        with self.assertRaises(inst.InstallError):
            inst.rollback(plan, self.rb, self.py, self.unit, UID, GID, [STAGED[10]])
        self.assertEqual(target.read_bytes(), b"pre-existing")

    def test_explicit_rollback_after_install(self):
        before = self.snapshot()
        self.run_install()
        self.assertEqual((self.py / CLONE_LOCK).read_bytes(), self.new[CLONE_LOCK])
        plan = inst.build_plan(self.stage, self.rb, self.src / inst.INVENTORY,
                               self.src / inst.MANIFEST)
        inst.rollback(plan, self.rb, self.py, self.unit, UID, GID)
        self.assertEqual(before, self.snapshot())

    def test_python_lock_modules_are_permitted(self):
        """Python lock dependencies are not filesystem lock files."""
        manifest = self.src / inst.MANIFEST
        text = manifest.read_text()

        assert "sqlite_v3_recovery_production_lock.py" in text
        assert "sqlite_v3_recovery_stage7_lock.py" in text

        plan = inst.build_plan(
            self.stage,
            self.rb,
            self.src / inst.INVENTORY,
            manifest,
        )

        self.assertIn(
            "sqlite_v3_recovery_production_lock.py",
            plan["preserved"],
        )
        self.assertIn(
            "sqlite_v3_recovery_stage7_lock.py",
            plan["staged"],
        )
        self.assertIn(
            "sqlite_v3_recovery_stage7_lock.py",
            plan["rollback"],
        )

    def test_clone_lock_changed_rollback_copy_rejected_before_writes(self):
        (self.rb / CLONE_LOCK).write_bytes(b"unexpected old lock")
        before = self.snapshot()
        with self.assertRaisesRegex(inst.InstallError, "Rollback file hash mismatch"):
            self.run_install()
        self.assertEqual(before, self.snapshot())

    def test_clone_lock_changed_deployed_copy_rejected_before_writes(self):
        (self.py / CLONE_LOCK).write_bytes(b"unexpected deployed lock")
        before = self.snapshot()
        with self.assertRaisesRegex(inst.InstallError, "Deployed file differs"):
            self.run_install()
        self.assertEqual(before, self.snapshot())

    def test_previous_inventory_categories_rejected(self):
        inv = self.src / inst.INVENTORY
        inv.write_text("\n".join(
            line for line in inv.read_text().splitlines()
            if not line.startswith(CLONE_LOCK + " ")
        ) + "\n")
        before = self.snapshot()
        with self.assertRaisesRegex(inst.InstallError, "16 staged and 10 rollback"):
            self.run_install()
        self.assertEqual(before, self.snapshot())

    def test_lock_file_in_manifest_rejected(self):
        manifest = self.src / inst.MANIFEST
        text = manifest.read_text().replace(PRESERVED[0], "sqlite-v3-recovery.lock")
        manifest.write_text(text)
        with self.assertRaises(inst.InstallError):
            self.run_install()

    def test_unsafe_manifest_filenames_rejected(self):
        for bad in ("another.lock", "../unsafe.py", "/tmp/unsafe.py"):
            with self.subTest(filename=bad):
                manifest = self.src / inst.MANIFEST
                original = manifest.read_text()
                try:
                    manifest.write_text(
                        original.replace(PRESERVED[0], bad)
                    )
                    with self.assertRaises(inst.InstallError):
                        inst.build_plan(
                            self.stage, self.rb,
                            self.src / inst.INVENTORY, manifest
                        )
                finally:
                    manifest.write_text(original)

    def test_inventory_counts_enforced(self):
        inv = self.src / inst.INVENTORY
        inv.write_text(inv.read_text().replace(f"{ROLLBACK[8]} ", "bogus ", 2))
        with self.assertRaises(inst.InstallError):
            self.run_install()


if __name__ == "__main__":
    unittest.main()
