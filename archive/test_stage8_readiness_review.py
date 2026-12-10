"""Offline tests for the evidence-only H2 readiness review."""

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import hws_stage8_readiness_review as tool


SOURCE = Path("/synthetic/source")
EVIDENCE = Path("/synthetic/evidence")
CHECKLIST = SOURCE / "checklist.json"
NOW = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def fixture():
    files = {}
    manifest = b"\n".join(f"runtime_{index}.py".encode() for index in range(44))
    sources = {"hws-stage8-deployment-manifest.txt": tool.sha(manifest)}
    files[SOURCE, "hws-stage8-deployment-manifest.txt"] = manifest
    sql = "sqlite_v3_recovery_production_snapshot.sql"
    files[SOURCE, sql] = b"-- static SQL source; never executed"
    sources[sql] = tool.sha(files[SOURCE, sql])
    for index in range(67):
        name, data = f"source_{index}.py", f"fixture {index}".encode()
        sources[name] = tool.sha(data)
        files[SOURCE, name] = data
    for name in sources:
        files[EVIDENCE, "stage8-m1-native-source/" + name] = files[SOURCE, name]
    h2_sources = dict(list(sources.items())[:68])
    for name in h2_sources:
        files[EVIDENCE, "stage8-h2-native-source/" + name] = files[SOURCE, name]
    recipe = b"synthetic inert launch recipe"
    files[SOURCE, tool.RECIPE] = recipe
    h2_driver = b"synthetic inert driver"
    h2 = {
        "source_hashes": h2_sources, "driver_sha256": tool.sha(h2_driver),
        **{key: False for key in (
            "native_execution_approved", "administrator_attestation_verified",
            "service_activation_approved", "list_jobs_approved",
        )},
    }
    result = {
        "baseline": "OBSERVED", "decision": "REVIEW", "fixture": False, "failure": None,
        "completed_queries": 9, "manager_authentication": {"uid": 0, "pid": 1},
        "audit": {
            "all_owned_children_reaped": True, "boot_reads": 2, "busctl_children": 9,
            "queries": [
                "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
                "Get", "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
            ], "violations": [],
        },
        "unit_path": {"standard_paths_only": True, "unexpected_count": 0},
        "operational_ready": False, "activation_authorised": False, "restore_authorised": False,
    }
    binding = {"source_hashes": sources, "driver_sha256": "a" * 64}
    attempt = {
        "status": "COMPLETED", "attempt": 1, "exit_status": 2,
        "binding_sha256": tool.sha(encoded(binding)), "result_digest": tool.digest(result),
        "driver_sha256": binding["driver_sha256"],
    }
    values = {
        "stage8-m1-final-integrity.json": {
            "source_hashes": sources, "full_tests_passed": 275, "backstop_violations": 0,
        },
        "stage8-m1-native-binding.json": binding,
        "stage8-m1-native-attempt.json": attempt,
        "stage8-m1-native-result.json": result,
        "stage8-h2-native-binding.json": h2,
    }
    for name, value in values.items():
        files[EVIDENCE, name] = encoded(value)
    files[EVIDENCE, "stage8_h2_native_driver.py"] = h2_driver
    packet = {
        "version": 1, "scope": "INERT_H2_ONLY", "recipe_sha256": tool.sha(recipe),
        "source_hashes": sources,
        "evidence_hashes": {name: tool.sha(files[EVIDENCE, name]) for name in tool.EVIDENCE},
    }
    files[EVIDENCE, tool.PACKET] = encoded(packet)
    checklist = {
        "version": 1, "scope": "INERT_H2_ONLY",
        "packet_sha256": tool.sha(encoded(packet)),
        "reviewed_at_utc": NOW.isoformat(),
        "valid_until_utc": (NOW + timedelta(minutes=30)).isoformat(),
        **{key: True for key in tool.CONDITIONS},
        "checks": {
            key: {"status": "CONFIRMED", "private_evidence_reference": "private-review"}
            for key in tool.ACTIONS
        },
    }
    files[SOURCE, CHECKLIST.name] = encoded(checklist)
    return files, checklist


class ReadinessReviewTests(unittest.TestCase):
    def review(self, files, *, exists=False):
        def read(root, name, limit=2 * 1024 * 1024):
            tool.relative_name(name)
            return files[Path(root), name]

        with (
            patch.object(tool, "read_relative", side_effect=read),
            patch.object(tool, "evidence_exists", return_value=exists),
            patch.object(tool, "runtime_roots", return_value=set()),
            patch.object(tool, "RECIPE_HASH", tool.sha(files[SOURCE, tool.RECIPE])),
        ):
            return tool.review(SOURCE, EVIDENCE, CHECKLIST, now=NOW)

    def repin(self, files):
        packet = tool.decode(files[EVIDENCE, tool.PACKET])
        packet["evidence_hashes"] = {
            name: tool.sha(files[EVIDENCE, name]) for name in tool.EVIDENCE
        }
        files[EVIDENCE, tool.PACKET] = encoded(packet)
        admin = tool.decode(files[SOURCE, CHECKLIST.name])
        admin["packet_sha256"] = tool.sha(encoded(packet))
        files[SOURCE, CHECKLIST.name] = encoded(admin)

    def test_unknown_checklist_reports_only_remaining_gates(self):
        files, admin = fixture()
        for value in admin["checks"].values():
            value.update(status="UNKNOWN", private_evidence_reference="")
        for key in tool.CONDITIONS:
            admin[key] = False
        admin.update(reviewed_at_utc=None, valid_until_utc=None)
        files[SOURCE, CHECKLIST.name] = encoded(admin)
        report = self.review(files)
        self.assertEqual(report["decision"], "BLOCKED")
        self.assertEqual([item["gate"] for item in report["blockers"]], ["A", "B", "C", "D", "E", "review_context"])
        self.assertFalse(report["operational_ready"])

    def test_confirmed_review_is_only_ready_for_separate_approval(self):
        files, _ = fixture()
        report = self.review(files)
        self.assertEqual(report["decision"], "READY_FOR_SEPARATE_H2_APPROVAL")
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["activation_authorised"])
        self.assertFalse(report["recovery_authorised"])
        self.assertFalse(report["operational_ready"])
        self.assertEqual(report["assessed_at_utc"], NOW.isoformat())
        self.assertEqual(report["valid_until_utc"], (NOW + timedelta(minutes=30)).isoformat())
        self.assertNotIn("private-review", json.dumps(report))

    def test_blank_reference_expiry_and_missing_controls_remain_blockers(self):
        for change in ("reference", "expired", "future", "overlong", "controls"):
            with self.subTest(change=change):
                files, admin = fixture()
                if change == "reference":
                    admin["checks"]["D"]["private_evidence_reference"] = " "
                elif change == "controls":
                    admin["state_change_controls_confirmed"] = False
                elif change == "expired":
                    admin["valid_until_utc"] = NOW.isoformat()
                elif change == "future":
                    admin["reviewed_at_utc"] = (NOW + timedelta(minutes=1)).isoformat()
                else:
                    admin["valid_until_utc"] = (NOW + timedelta(hours=2)).isoformat()
                files[SOURCE, CHECKLIST.name] = encoded(admin)
                self.assertEqual(self.review(files)["decision"], "BLOCKED")

    def test_source_recipe_and_frozen_source_drift_are_errors(self):
        for key in (
            (SOURCE, "source_0.py"), (SOURCE, tool.RECIPE),
            (EVIDENCE, "stage8-m1-native-source/source_0.py"),
            (EVIDENCE, "stage8-h2-native-source/source_0.py"),
        ):
            with self.subTest(key=key):
                files, _ = fixture()
                files[key] += b"changed"
                with self.assertRaises(tool.ReviewError):
                    self.review(files)

    def test_tampered_or_incomplete_m1_receipt_never_counts_as_observed(self):
        for change in ("hash", "started", "digest", "bool", "shape"):
            with self.subTest(change=change):
                files, _ = fixture()
                if change == "hash":
                    files[EVIDENCE, "stage8-m1-native-result.json"] += b" "
                elif change in ("started", "digest"):
                    attempt = tool.decode(files[EVIDENCE, "stage8-m1-native-attempt.json"])
                    attempt["status" if change == "started" else "result_digest"] = "INVALID"
                    files[EVIDENCE, "stage8-m1-native-attempt.json"] = encoded(attempt)
                    self.repin(files)
                else:
                    result = tool.decode(files[EVIDENCE, "stage8-m1-native-result.json"])
                    if change == "bool":
                        result["manager_authentication"]["pid"] = True
                    else:
                        result["unit_path"] = []
                    files[EVIDENCE, "stage8-m1-native-result.json"] = encoded(result)
                    attempt = tool.decode(files[EVIDENCE, "stage8-m1-native-attempt.json"])
                    attempt["result_digest"] = tool.digest(result)
                    files[EVIDENCE, "stage8-m1-native-attempt.json"] = encoded(attempt)
                    self.repin(files)
                with self.assertRaises(tool.ReviewError):
                    self.review(files)

    def test_changed_h2_permissions_or_existing_attempt_block_prelaunch_review(self):
        files, _ = fixture()
        with self.assertRaisesRegex(tool.ReviewError, "h2_attempt_already_consumed"):
            self.review(files, exists=True)
        h2 = tool.decode(files[EVIDENCE, "stage8-h2-native-binding.json"])
        h2["service_activation_approved"] = True
        files[EVIDENCE, "stage8-h2-native-binding.json"] = encoded(h2)
        self.repin(files)
        with self.assertRaisesRegex(tool.ReviewError, "h2_disabled_binding_changed"):
            self.review(files)

    def test_new_runtime_entrypoint_requires_fresh_manifest_review(self):
        files, _ = fixture()
        with (
            patch.object(tool, "read_relative", side_effect=lambda root, name, *args: files[root, name]),
            patch.object(tool, "RECIPE_HASH", tool.sha(files[SOURCE, tool.RECIPE])),
            patch.object(tool, "runtime_roots", return_value={"sqlite_v3_recovery_stage8_new.py"}),
        ):
            with self.assertRaisesRegex(tool.ReviewError, "unreviewed_runtime_sources"):
                tool.packet_evidence(SOURCE, EVIDENCE)

    def test_wrong_scope_types_and_packet_binding_are_rejected(self):
        for key, value in (
            ("scope", "RECOVERY"), ("version", True), ("packet_sha256", "0" * 64),
            ("administrator_review_completed", "yes"), ("reviewed_at_utc", "invalid"),
        ):
            with self.subTest(key=key):
                files, admin = fixture()
                admin[key] = value
                files[SOURCE, CHECKLIST.name] = encoded(admin)
                with self.assertRaises(tool.ReviewError):
                    self.review(files)
        for value in (b'{"version":1,"version":1}', b'{"value":NaN}'):
            with self.assertRaises(tool.ReviewError):
                tool.decode(value)

    def test_traversal_is_rejected_before_open_and_changed_file_is_rejected(self):
        with patch.object(os, "open") as opened:
            for name in ("../weather.db", "/weather.db", "nested/../file.py"):
                with self.assertRaises(tool.ReviewError):
                    tool.read_relative(SOURCE, name)
            opened.assert_not_called()
        before = SimpleNamespace(st_mode=0o100600, st_nlink=1, st_size=3, st_dev=1,
                                 st_ino=2, st_mtime_ns=3, st_ctime_ns=4)
        after = SimpleNamespace(**{**vars(before), "st_mtime_ns": 5})

        class FixtureStream(io.BytesIO):
            def fileno(self):
                return 72

        with ExitStack() as stack:
            stack.enter_context(patch.object(os, "open", side_effect=[71, 72]))
            stack.enter_context(patch.object(os, "close"))
            stack.enter_context(patch.object(os, "fdopen", return_value=FixtureStream(b"abc")))
            stack.enter_context(patch.object(os, "fstat", side_effect=[before, after]))
            with self.assertRaisesRegex(tool.ReviewError, "evidence_changed_during_read"):
                tool.read_relative(SOURCE, "fixture.json")

    def test_cli_surfaces_missing_evidence_and_refuses_root_before_reads(self):
        argv = ["--evidence-dir", str(EVIDENCE), "--checklist", str(CHECKLIST)]
        for uid, error in ((1000, FileNotFoundError("PRIVATE_PATH")), (0, AssertionError("must not read"))):
            with (
                self.subTest(uid=uid),
                patch.object(os, "geteuid", return_value=uid),
                patch.object(tool, "review", side_effect=error) as reviewed,
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(tool.main(argv), 3)
                report = json.loads(output.getvalue())
                self.assertEqual(report["decision"], "BLOCKED")
                self.assertIn("error", report)
                self.assertNotIn("PRIVATE_PATH", output.getvalue())
                if uid == 0:
                    reviewed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
