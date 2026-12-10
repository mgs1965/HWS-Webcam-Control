#!/usr/bin/env python3
"""Stage 8 release-integrity tests using source reads and disposable copies."""

from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import sqlite_v3_recovery_stage8_deployment as deployment
import sqlite_v3_recovery_stage8_installer as installer

SOURCE_ROOT = Path(__file__).resolve().parent
INSTALLER = "sqlite_v3_recovery_stage8_installer.py"
EVIDENCE_MODULES = (
    "sqlite_v3_recovery_production_evidence.py",
    "sqlite_v3_recovery_production_evidence_coordinator.py",
)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="hws-stage8-deployment-tests-", dir="/tmp",
        )
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name)
        self.manifest = self.source / deployment.MANIFEST
        self.entries = installer.parse_manifest(SOURCE_ROOT / deployment.MANIFEST)
        for name in (*self.entries, INSTALLER):
            shutil.copyfile(SOURCE_ROOT / name, self.source / name)

    def test_real_manifest_preserves_runtime_targets_and_excludes_installer(self):
        result = deployment.validate_manifest(SOURCE_ROOT)
        self.assertEqual(len(result["targets"]), 44)
        self.assertEqual(set(result["targets"]), set(self.entries))
        self.assertTrue((SOURCE_ROOT / INSTALLER).is_file())
        self.assertNotIn(INSTALLER, result["targets"])
        for name in (*EVIDENCE_MODULES, "sqlite_v3_recovery_stage8_deployment.py"):
            self.assertIn(name, result["targets"])
        for name, target in result["targets"].items():
            expected = (
                deployment.UNIT_DESTINATION if name == deployment.UNIT_SOURCE
                else deployment.PYTHON_DESTINATION / name
            )
            self.assertEqual(target, expected)
        for dependencies in result["dependencies"].values():
            self.assertLessEqual(dependencies, result["targets"].keys())

    def test_manifest_copy_validates_without_checkout_imports(self):
        result = deployment.validate_manifest(self.source)
        self.assertEqual(set(result["targets"]), set(self.entries))

    def test_installed_layout_binds_the_unit_destination_without_source_fallback(self):
        destination = self.source / "systemd" / "hws-stage8-davis-clone@.service"
        destination.parent.mkdir()
        (self.source / deployment.UNIT_SOURCE).rename(destination)
        with patch.object(deployment, "UNIT_DESTINATION", destination):
            fingerprints = deployment.source_fingerprints(self.source, installed=True)
            result = deployment.validate_manifest(self.source, installed=True)
            self.assertEqual(len(fingerprints), 44)
            self.assertEqual(
                result["requirements"][deployment.UNIT_SOURCE].sha256,
                fingerprints[deployment.UNIT_SOURCE],
            )
            self.assertEqual(result["targets"][deployment.UNIT_SOURCE], destination)
            with self.assertRaisesRegex(RuntimeError, "Deployment source missing"):
                deployment.source_fingerprints(self.source)

    def test_installer_added_to_manifest_is_rejected(self):
        with self.manifest.open("a") as handle:
            handle.write(f"{INSTALLER}\n")
        with self.assertRaisesRegex(RuntimeError, f"Unrelated deployment sources: {INSTALLER}"):
            deployment.validate_manifest(self.source)

    def test_unrelated_45th_artifact_is_rejected(self):
        name = "unrelated_release_tool.py"
        (self.source / name).write_text('"""Not a runtime dependency."""\n')
        with self.manifest.open("a") as handle:
            handle.write(f"{name}\n")
        with self.assertRaisesRegex(RuntimeError, f"Unrelated deployment sources: {name}"):
            deployment.validate_manifest(self.source)

    def test_missing_evidence_sources_are_rejected(self):
        for name in EVIDENCE_MODULES:
            with self.subTest(source=name):
                (self.source / name).unlink()
                try:
                    with self.assertRaisesRegex(RuntimeError, f"Deployment source missing: {name}"):
                        deployment.validate_manifest(self.source)
                finally:
                    shutil.copyfile(SOURCE_ROOT / name, self.source / name)

    def test_evidence_dependencies_omitted_from_manifest_are_rejected(self):
        original = self.manifest.read_text()
        for name in EVIDENCE_MODULES:
            with self.subTest(dependency=name):
                self.manifest.write_text(
                    "\n".join(line for line in original.splitlines() if line != name) + "\n"
                )
                with self.assertRaisesRegex(RuntimeError, f"Incomplete deployment manifest: {name}"):
                    deployment.validate_manifest(self.source)
        self.manifest.write_text(original)

    def test_imported_installer_is_not_excluded_from_dependency_closure(self):
        for name in (
            "sqlite_v3_recovery_stage8_service.py",
            "sqlite_v3_recovery_production_evidence.py",
        ):
            with self.subTest(importer=name):
                source = self.source / name
                original = source.read_text()
                source.write_text(original + "\nimport sqlite_v3_recovery_stage8_installer\n")
                try:
                    with self.assertRaisesRegex(
                        RuntimeError, f"Incomplete deployment manifest: {INSTALLER}",
                    ):
                        deployment.validate_manifest(self.source)
                finally:
                    source.write_text(original)

    def test_additional_stage8_runtime_root_requires_manifest_entry(self):
        name = "sqlite_v3_recovery_stage8_extra_runtime.py"
        (self.source / name).write_text('"""New runtime root."""\n')
        with self.assertRaisesRegex(RuntimeError, f"Incomplete deployment manifest: {name}"):
            deployment.validate_manifest(self.source)

    def test_missing_containment_hardening_is_rejected(self):
        source = self.source / deployment.UNIT_SOURCE
        original = source.read_text()
        for setting in (
            "Delegate=no", "ProtectControlGroups=yes", "CapabilityBoundingSet=",
            "AmbientCapabilities=",
        ):
            with self.subTest(setting=setting):
                source.write_text(original.replace(setting + "\n", ""))
                with self.assertRaisesRegex(RuntimeError, "containment hardening"):
                    deployment.validate_manifest(self.source)
        source.write_text(original)

    def test_overridden_or_misplaced_containment_hardening_is_rejected(self):
        source = self.source / deployment.UNIT_SOURCE
        original = source.read_text()
        alternatives = (
            original + "\n Delegate=yes\n",
            original.replace("ProtectControlGroups=yes\n", "").replace(
                "[Service]", "ProtectControlGroups=yes\n\n[Service]",
            ),
        )
        for content in alternatives:
            with self.subTest(content=content):
                source.write_text(content)
                with self.assertRaisesRegex(RuntimeError, "containment hardening"):
                    deployment.validate_manifest(self.source)
        source.write_text(original)

    def test_actual_inventory_matches_source_and_existing_deployment_contract(self):
        plan = installer.build_plan(
            SOURCE_ROOT, SOURCE_ROOT,
            SOURCE_ROOT / installer.INVENTORY, SOURCE_ROOT / deployment.MANIFEST,
        )
        self.assertEqual(
            (
                len(plan["manifest"]), len(plan["staged"]), len(plan["rollback"]),
                len(plan["preserved"]), len(plan["new"]),
            ),
            (44, 16, 10, 28, 6),
        )
        self.assertIn("sqlite_v3_recovery_stage7_lock.py", plan["staged"])
        self.assertIn("sqlite_v3_recovery_stage7_lock.py", plan["rollback"])
        self.assertNotIn("sqlite_v3_recovery_stage7_lock.py", plan["preserved"])
        self.assertLessEqual(plan["staged"].keys(), set(plan["manifest"]))
        for name, expected in plan["staged"].items():
            with self.subTest(source=name):
                self.assertEqual(installer.sha256_file(SOURCE_ROOT / name), expected)


if __name__ == "__main__":
    unittest.main()
