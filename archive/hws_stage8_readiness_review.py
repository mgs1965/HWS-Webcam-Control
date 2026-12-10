#!/usr/bin/env python3
"""Review existing H2 readiness evidence; never probe the host or grant permission."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat


RECIPE = "stage8-h2-administrator-launch-argv.json"
RECIPE_HASH = "e212bc212d7ef21cc555bf66c430adf09b7138687c90996f073cf9309a043d47"
PACKET = "stage8-readiness-packet.json"
EVIDENCE = (
    "stage8-m1-final-integrity.json",
    "stage8-m1-native-binding.json",
    "stage8-m1-native-attempt.json",
    "stage8-m1-native-result.json",
    "stage8-h2-native-binding.json",
    "stage8_h2_native_driver.py",
)
ACTIONS = {
    "A": "Administrator: verify effective defaults, drop-ins and inherited configuration privately.",
    "B": "Administrator: verify every exact property/reset against the installed implementation.",
    "C": "Administrator: verify fail semantics and current exact-target absence without a test launch.",
    "D": "Administrator: verify the complete effects graph, dependency readiness and change controls.",
    "E": "Administrator: own the exact bounded lifecycle and conditional-cleanup commands.",
}
CONDITIONS = {
    "administrator_review_completed": "Complete the administrator's private A-E review.",
    "configuration_unchanged_since_review": "Confirm relevant configuration/package state is unchanged.",
    "manager_continuity_verified_by_administrator": "Verify relevant host/manager continuity privately.",
    "state_change_controls_confirmed": "Coordinate administrator control of intervening relevant changes.",
}


class ReviewError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ReviewError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def pairs(values):
    result = {}
    for key, value in values:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def decode(data):
    try:
        return json.loads(
            data, object_pairs_hook=pairs,
            parse_constant=lambda value: require(False, "nonfinite_json_number"),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ReviewError("invalid_json") from error


def relative_name(name):
    require(type(name) is str and bool(name), "invalid_relative_name")
    parts = name.split("/")
    require(all(part not in ("", ".", "..") for part in parts), "invalid_relative_name")
    require(not PurePosixPath(name).is_absolute(), "invalid_relative_name")
    return parts


def read_relative(root, name, limit=2 * 1024 * 1024):
    parts = relative_name(name)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            next_directory = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory,
            )
            os.close(directory)
            directory = next_directory
        descriptor = os.open(
            parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
        )
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "invalid_evidence_file")
            require(before.st_size <= limit, "evidence_size_limit")
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        require(len(data) <= limit, "evidence_size_limit")
        require(
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "evidence_changed_during_read",
        )
        return data
    finally:
        os.close(directory)


def source_map(value, count):
    require(type(value) is dict and len(value) == count, "invalid_source_inventory")
    for name, fingerprint in value.items():
        relative_name(name)
        require(
            name == ".github/workflows/test.yml"
            or ("/" not in name and Path(name).suffix in (".py", ".sql", ".txt", ".service")),
            "invalid_source_inventory",
        )
        require(type(fingerprint) is str and re.fullmatch("[0-9a-f]{64}", fingerprint), "invalid_hash")
    return value


def evidence_exists(root, name):
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True
    finally:
        os.close(directory)


def runtime_roots(root):
    return {
        name for name in os.listdir(root)
        if name.startswith("sqlite_v3_recovery_stage8_") and name.endswith(".py")
        and name != "sqlite_v3_recovery_stage8_installer.py"
    }


def packet_evidence(source, evidence):
    packet_bytes = read_relative(evidence, PACKET, 65536)
    packet = decode(packet_bytes)
    require(
        type(packet) is dict and type(packet.get("version")) is int
        and packet["version"] == 1 and packet.get("scope") == "INERT_H2_ONLY",
        "invalid_packet_scope",
    )
    require(packet.get("recipe_sha256") == RECIPE_HASH, "unexpected_recipe")
    require(sha(read_relative(source, RECIPE)) == RECIPE_HASH, "recipe_changed")
    hashes = packet.get("evidence_hashes")
    require(type(hashes) is dict and set(hashes) == set(EVIDENCE), "invalid_evidence_inventory")
    values = {}
    for name in EVIDENCE:
        data = read_relative(evidence, name)
        require(sha(data) == hashes[name], "evidence_hash_mismatch:" + name)
        if name.endswith(".json"):
            values[name] = decode(data)
            require(type(values[name]) is dict, "invalid_evidence_object")
    sources = source_map(packet.get("source_hashes"), 69)
    require(not (runtime_roots(source) - set(sources)), "unreviewed_runtime_sources")
    for name, fingerprint in sources.items():
        require(sha(read_relative(source, name)) == fingerprint, "source_changed:" + name)
        require(
            sha(read_relative(evidence, "stage8-m1-native-source/" + name)) == fingerprint,
            "m1_frozen_source_changed:" + name,
        )
    manifest = read_relative(source, "hws-stage8-deployment-manifest.txt").decode("ascii")
    entries = [line.strip() for line in manifest.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    require(len(entries) == len(set(entries)) == 44, "runtime_contract_changed")
    validated = values["stage8-m1-final-integrity.json"]
    require(
        validated.get("source_hashes") == sources
        and type(validated.get("full_tests_passed")) is int and validated["full_tests_passed"] == 275
        and type(validated.get("backstop_violations")) is int and validated["backstop_violations"] == 0,
        "historical_source_validation_invalid",
    )
    binding = values["stage8-m1-native-binding.json"]
    attempt = values["stage8-m1-native-attempt.json"]
    result = values["stage8-m1-native-result.json"]
    unit_path = result.get("unit_path")
    authentication = result.get("manager_authentication")
    audit = result.get("audit")
    require(
        type(unit_path) is dict and type(authentication) is dict and type(audit) is dict,
        "m1_observation_invalid",
    )
    require(binding.get("source_hashes") == sources, "m1_source_binding_mismatch")
    require(
        attempt.get("status") == "COMPLETED"
        and type(attempt.get("attempt")) is int and attempt["attempt"] == 1
        and type(attempt.get("exit_status")) is int and attempt["exit_status"] == 2
        and attempt.get("binding_sha256") == hashes["stage8-m1-native-binding.json"]
        and attempt.get("result_digest") == digest(result)
        and attempt.get("driver_sha256") == binding.get("driver_sha256"),
        "m1_completed_receipt_invalid",
    )
    require(
        result.get("baseline") == "OBSERVED" and result.get("decision") == "REVIEW"
        and result.get("fixture") is False and result.get("failure") is None
        and authentication == {"uid": 0, "pid": 1}
        and all(type(authentication.get(key)) is int for key in ("uid", "pid"))
        and type(result.get("completed_queries")) is int and result["completed_queries"] == 9
        and all(type(audit.get(key)) is int for key in ("boot_reads", "busctl_children"))
        and audit == {
            "all_owned_children_reaped": True, "boot_reads": 2, "busctl_children": 9,
            "queries": [
                "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
                "Get", "GetNameOwner", "GetId", "GetConnectionUnixUser", "GetConnectionUnixProcessID",
            ], "violations": [],
        }
        and all(result.get(key) is False for key in (
            "operational_ready", "activation_authorised", "restore_authorised",
        ))
        and unit_path.get("standard_paths_only") is True
        and type(unit_path.get("unexpected_count")) is int and unit_path["unexpected_count"] == 0,
        "m1_observation_invalid",
    )
    h2 = values["stage8-h2-native-binding.json"]
    require(
        all(h2.get(key) is False for key in (
            "native_execution_approved", "administrator_attestation_verified",
            "service_activation_approved", "list_jobs_approved",
        ))
        and h2.get("driver_sha256") == hashes["stage8_h2_native_driver.py"],
        "h2_disabled_binding_changed",
    )
    for name, fingerprint in source_map(h2.get("source_hashes"), 68).items():
        require(
            sha(read_relative(evidence, "stage8-h2-native-source/" + name)) == fingerprint,
            "h2_frozen_source_changed:" + name,
        )
    for name in ("stage8-h2-native-attempt.json", "stage8-h2-native-result.json"):
        require(not evidence_exists(evidence, name), "h2_attempt_already_consumed")
    return sha(packet_bytes)


def timestamp(value):
    require(type(value) is str, "invalid_review_time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ReviewError("invalid_review_time") from error
    require(parsed.utcoffset() == timedelta(0), "review_time_must_be_utc")
    return parsed


def review(source, evidence, checklist, *, now=None):
    current = now or datetime.now(timezone.utc)
    packet_hash = packet_evidence(source, evidence)
    admin = decode(read_relative(checklist.parent, checklist.name, 16384))
    require(
        type(admin) is dict and type(admin.get("version")) is int and admin["version"] == 1
        and admin.get("scope") == "INERT_H2_ONLY" and admin.get("packet_sha256") == packet_hash,
        "checklist_scope_or_packet_mismatch",
    )
    checks = admin.get("checks")
    require(type(checks) is dict and set(checks) == set(ACTIONS), "invalid_admin_checklist")
    blockers = []
    statuses = {}
    for key, action in ACTIONS.items():
        item = checks[key]
        require(
            type(item) is dict and set(item) == {"status", "private_evidence_reference"}
            and type(item["status"]) is str
            and item["status"] in ("CONFIRMED", "NOT CONFIRMED", "UNKNOWN")
            and type(item["private_evidence_reference"]) is str
            and len(item["private_evidence_reference"]) <= 160,
            "invalid_admin_check:" + key,
        )
        statuses[key] = item["status"]
        if item["status"] != "CONFIRMED" or not item["private_evidence_reference"].strip():
            blockers.append({"gate": key, "action": action})
    missing_context = []
    for key in CONDITIONS:
        require(type(admin.get(key)) is bool, "invalid_admin_condition:" + key)
        if admin[key] is not True:
            missing_context.append(key)
    if admin.get("reviewed_at_utc") is None and admin.get("valid_until_utc") is None:
        missing_context.append("current_review_window")
    else:
        reviewed = timestamp(admin.get("reviewed_at_utc"))
        expires = timestamp(admin.get("valid_until_utc"))
        if not (reviewed <= current < expires and timedelta(0) < expires - reviewed <= timedelta(hours=1)):
            missing_context.append("current_review_window")
    if missing_context:
        blockers.append({
            "gate": "review_context", "missing": missing_context,
            "action": "Administrator: complete the checklist's review time, continuity and change-control confirmations.",
        })
    return {
        "report": "STAGE8_CONSOLIDATED_H2_READINESS", "scope": "INERT_H2_ONLY",
        "assessed_at_utc": current.isoformat(),
        "administrator_reviewed_at_utc": admin.get("reviewed_at_utc"),
        "valid_until_utc": admin.get("valid_until_utc"),
        "decision": "BLOCKED" if blockers else "READY_FOR_SEPARATE_H2_APPROVAL",
        "machine_checks": "UNCHANGED_SOURCE_AND_HISTORICAL_EVIDENCE_VERIFIED",
        "historical_source_tests": 275, "runtime_files": 44,
        "m1": "COMPLETED_PERMISSION_CONSUMED", "h2": "NOT_EXECUTED_APPROVALS_DISABLED",
        "administrator_checks": statuses, "blockers": blockers,
        "assessment_basis": "Historical file evidence plus administrator assertions; no live host verification.",
        "operational_ready": False, "activation_authorised": False, "recovery_authorised": False,
        "packet_sha256": packet_hash,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).absolute().parent)
    parser.add_argument("--checklist", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        require(os.geteuid() != 0, "unprivileged_caller_required")
        result = review(args.source_root, args.evidence_dir, args.checklist)
    except (OSError, ReviewError, UnicodeError) as error:
        result = {
            "report": "STAGE8_CONSOLIDATED_H2_READINESS", "decision": "BLOCKED",
            "error": str(error) if isinstance(error, ReviewError) else "required_evidence_unreadable",
            "category": type(error).__name__, "operational_ready": False,
            "activation_authorised": False, "recovery_authorised": False,
        }
        print(json.dumps(result, sort_keys=True, indent=2))
        return 3
    print(json.dumps(result, sort_keys=True, indent=2))
    return 2 if result["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
