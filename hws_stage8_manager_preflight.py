#!/usr/bin/env python3
"""Source-only M1 manager UnitPath observation; never grants permission."""

import argparse
import json
import os
import re
import stat

from hws_stage8_api_preflight import ObservationFailure, _capture
from hws_stage8_host_preflight import REASONS, _manager_identity


STANDARD_PATHS = frozenset((
    "/etc/systemd/system.control", "/run/systemd/system.control",
    "/run/systemd/transient", "/run/systemd/generator.early",
    "/etc/systemd/system", "/etc/systemd/system.attached",
    "/run/systemd/system", "/run/systemd/system.attached",
    "/run/systemd/generator", "/usr/local/lib/systemd/system",
    "/lib/systemd/system", "/usr/lib/systemd/system",
    "/run/systemd/generator.late",
))
SAFE_REASONS = frozenset((
    "unprivileged_caller_required", "invalid_backend", "query_sequence_rejected",
    "identity_changed", "untrusted_busctl", "unsupported_reply",
    "invalid_manager_identity", "manager_not_root_pid1", "invalid_unit_path", "unit_path_limit",
    "query_timeout", "query_output_limit", "query_failed", "child_cleanup_timeout",
))


def _result():
    return {
        "version": 1, "profile": "M1-MANAGER-UNITPATH", "decision": "REVIEW",
        "baseline": "NOT_REQUESTED", "operational_ready": False,
        "activation_authorised": False, "restore_authorised": False,
        "fixture": False, "checks": {}, "completed_queries": 0,
        "identity_digest": None, "unit_path": None, "failure": None,
        "not_assessed": [
            "effective_loaded_defaults_and_dropins", "transient_property_support",
            "collision_and_fail_semantics", "collateral_unit_operations",
            "dependency_readiness", "lifecycle_and_cleanup_ownership",
            "containment_and_recovery_readiness",
        ],
    }


def _paths(value):
    if (
        type(value) is not dict or set(value) != {"type", "data"}
        or value["type"] != "as" or type(value["data"]) is not list
    ):
        raise ObservationFailure("unsupported_reply")
    paths = value["data"]
    if len(paths) > 64:
        raise ObservationFailure("unit_path_limit")
    for path in paths:
        if (
            type(path) is not str or not path.startswith("/")
            or any(part in (".", "..") for part in path.split("/"))
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in path)
        ):
            raise ObservationFailure("invalid_unit_path")
        if len(path.encode("utf-8")) > 4096:
            raise ObservationFailure("unit_path_limit")
    return paths


def _provider():
    from sqlite_v3_recovery_stage8_authorisation import strict_json, _trusted_directories
    from sqlite_v3_recovery_stage8_subprocess import BUSCTL, SystemdSupervisor

    class ManagerSupervisor(SystemdSupervisor):
        def __init__(self):
            self.completed_queries = 0
            self.owner = None
            self.bus_id_before = None

        def _call(self, destination, path, interface, method, signature, arguments, reply_type):
            index = self.completed_queries
            if index in (0, 1, 2, 3, 5, 6, 7, 8):
                position = index if index < 4 else index - 5
                query, sig, args, reply = (
                    ("GetNameOwner", "s", ("org.freedesktop.systemd1",), "s"),
                    ("GetId", "", (), "s"),
                    ("GetConnectionUnixUser", "s", (self.owner,), "u"),
                    ("GetConnectionUnixProcessID", "s", (self.owner,), "u"),
                )[position]
                expected = (
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", query, sig, args, reply,
                )
            elif index == 4:
                expected = (
                    self.owner, "/org/freedesktop/systemd1",
                    "org.freedesktop.DBus.Properties", "Get", "ss",
                    ("org.freedesktop.systemd1.Manager", "UnitPath"), "v",
                )
            else:
                raise ObservationFailure("query_sequence_rejected")
            if (
                destination, path, interface, method, signature, tuple(arguments), reply_type,
            ) != expected:
                raise ObservationFailure("query_sequence_rejected")
            _trusted_directories(BUSCTL.parent)
            info = BUSCTL.lstat()
            if (
                BUSCTL.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022
                or not stat.S_ISREG(info.st_mode)
            ):
                raise ObservationFailure("untrusted_busctl")
            command = [
                str(BUSCTL), "--system", "--json=short", "--no-pager", "--timeout=5s",
                "call", destination, path, interface, method,
            ]
            if signature:
                command.extend((signature, *arguments))
            value = strict_json(_capture(command))
            if (
                type(value) is not dict or set(value) != {"type", "data"}
                or value["type"] != reply_type or type(value["data"]) is not list
                or len(value["data"]) != 1
            ):
                raise ObservationFailure("unsupported_reply")
            value = value["data"][0]
            if index in (0, 5):
                if type(value) is not str or re.fullmatch(r":[0-9]+\.[0-9]+", value) is None:
                    raise ObservationFailure("invalid_manager_identity")
                if index == 5 and value != self.owner:
                    raise ObservationFailure("identity_changed")
                self.owner = value
            if index in (1, 6):
                if type(value) is not str or re.fullmatch("[0-9a-f]{32}", value) is None:
                    raise ObservationFailure("invalid_manager_identity")
                if index == 6 and value != self.bus_id_before:
                    raise ObservationFailure("identity_changed")
                self.bus_id_before = value
            if index in (2, 3, 7, 8):
                expected_identity = 0 if index in (2, 7) else 1
                if type(value) is not int or value != expected_identity:
                    raise ObservationFailure("manager_not_root_pid1")
            self.completed_queries += 1
            return value

        def unit_paths(self, manager):
            return _paths(self._call(
                manager[1], "/org/freedesktop/systemd1",
                "org.freedesktop.DBus.Properties", "Get", "ss",
                ("org.freedesktop.systemd1.Manager", "UnitPath"), "v",
            ))

    return ManagerSupervisor()


def inspect_host():
    result = _result()
    result["baseline"] = "NOT_OBSERVED"
    provider = None
    phase = "caller_identity"
    try:
        uid = os.geteuid()
        if type(uid) is not int or uid <= 0:
            raise ObservationFailure("unprivileged_caller_required")
        result["checks"][phase] = True
        phase = "adapter"
        from sqlite_v3_recovery_stage8_authorisation import canonical_digest, canonical_uuid

        provider = _provider()
        if type(provider.fixture) is not bool:
            raise ObservationFailure("invalid_backend")
        result["fixture"] = provider.fixture
        phase = "boot_before"
        boot = canonical_uuid(provider.boot_id())
        result["checks"][phase] = True
        phase = "manager_before"
        manager = _manager_identity(provider.manager())
        result["checks"][phase] = True
        phase = "unit_path"
        paths = provider.unit_paths(manager)
        result["checks"][phase] = True
        phase = "manager_after"
        latest_manager = _manager_identity(provider.manager())
        result["checks"][phase] = True
        phase = "boot_after"
        latest_boot = canonical_uuid(provider.boot_id())
        result["checks"][phase] = True
        phase = "identity_continuity"
        if latest_boot != boot or latest_manager != manager or provider.completed_queries != 9:
            raise ObservationFailure("identity_changed")
        result["checks"][phase] = True
        result["identity_digest"] = canonical_digest({"boot": boot, "manager": manager})
        recognised = [path for path in paths if path in STANDARD_PATHS]
        result["unit_path"] = {
            "entries": recognised, "count": len(paths),
            "unexpected_count": len(paths) - len(recognised),
            "standard_paths_only": len(paths) == len(recognised),
            "digest": canonical_digest({"paths": paths}),
        }
        result["manager_authentication"] = {"uid": 0, "pid": 1}
        result["baseline"] = "OBSERVED"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        result["checks"][phase] = False
        reason = str(exc)
        result["failure"] = {
            "check": phase, "category": type(exc).__name__,
            "reason": reason if isinstance(exc, ObservationFailure) and reason in SAFE_REASONS
            else REASONS.get(reason, "observation_failed"),
        }
        if isinstance(exc, OSError) and type(exc.errno) is int:
            result["failure"]["errno"] = exc.errno
    if provider is not None:
        result["completed_queries"] = provider.completed_queries
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inspect-host", action="store_true",
        help="Perform only the separately approved M1 manager UnitPath observation",
    )
    args = parser.parse_args(argv)
    result = inspect_host() if args.inspect_host else _result()
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
