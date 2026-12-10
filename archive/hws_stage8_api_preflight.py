#!/usr/bin/env python3
"""Source-only H2 diagnostic API observation; never grants permission."""

import argparse
import json
import os
import re
import selectors
import stat
import subprocess
import time

from hws_stage8_host_preflight import REASONS, _manager_identity, _result


TARGET_UNIT = "hws-stage8-reconcile-fd9b066f-de7e-4c41-aef7-4fada7d73ee5.service"
MAX_STDOUT = 256 * 1024
MAX_STDERR = 8 * 1024
QUERY_TIMEOUT = 6


class ObservationFailure(RuntimeError):
    """A fixed, non-sensitive observation failure code."""


def _capture(command):
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    child = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        bufsize=0, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    reaped = False
    try:
        deadline = time.monotonic() + QUERY_TIMEOUT
        with selectors.DefaultSelector() as selector:
            for name, limit in (("stdout", MAX_STDOUT), ("stderr", MAX_STDERR)):
                selector.register(getattr(child, name), selectors.EVENT_READ, (name, limit))
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ObservationFailure("query_timeout")
                ready = selector.select(remaining)
                if not ready:
                    raise ObservationFailure("query_timeout")
                for key, _ in ready:
                    name, limit = key.data
                    buffer = buffers[name]
                    chunk = os.read(key.fd, min(65536, limit - len(buffer) + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffer.extend(chunk)
                    if len(buffer) > limit:
                        raise ObservationFailure("query_output_limit")
            try:
                status = child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ObservationFailure("query_timeout") from None
            reaped = True
            if status != 0:
                raise ObservationFailure("query_failed")
        return buffers["stdout"].decode("utf-8")
    finally:
        try:
            if not reaped:
                if child.poll() is None:
                    child.kill()
                try:
                    child.wait(timeout=QUERY_TIMEOUT)
                except subprocess.TimeoutExpired:
                    raise ObservationFailure("child_cleanup_timeout") from None
        finally:
            try:
                child.stdout.close()
            finally:
                child.stderr.close()


def _provider():
    from sqlite_v3_recovery_stage8_authorisation import strict_json, _trusted_directories
    from sqlite_v3_recovery_stage8_subprocess import BUSCTL, SystemdSupervisor

    class DiagnosticSupervisor(SystemdSupervisor):
        # Retain runtime identity/property parsers, but bound capture without
        # modifying the runtime transport or monkey-patching subprocess.
        def __init__(self):
            self.completed_queries = 0
            self.owner = None
            self.unit_path = None

        def _call(self, destination, path, interface, method, signature, arguments, reply_type):
            index = self.completed_queries
            if index in (0, 1, 2, 3, 7, 8, 9, 10):
                position = index if index < 4 else index - 7
                expected_method, expected_signature, expected_arguments, expected_reply = (
                    ("GetNameOwner", "s", ("org.freedesktop.systemd1",), "s"),
                    ("GetId", "", (), "s"),
                    ("GetConnectionUnixUser", "s", (self.owner,), "u"),
                    ("GetConnectionUnixProcessID", "s", (self.owner,), "u"),
                )[position]
                expected = (
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", expected_method, expected_signature,
                    expected_arguments, expected_reply,
                )
            elif index == 4:
                expected = (
                    self.owner, "/org/freedesktop/systemd1",
                    "org.freedesktop.systemd1.Manager", "GetUnit", "s", (TARGET_UNIT,), "o",
                )
            elif index in (5, 6):
                expected = (
                    self.owner, self.unit_path, "org.freedesktop.DBus.Properties",
                    "GetAll", "s",
                    ("org.freedesktop.systemd1." + ("Unit" if index == 5 else "Service"),),
                    "a{sv}",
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
            if index in (0, 7):
                if type(value) is not str or re.fullmatch(r":[0-9]+\.[0-9]+", value) is None:
                    raise ObservationFailure("invalid_manager_identity")
                self.owner = value
            if index == 4:
                if (
                    type(value) is not str
                    or re.fullmatch(r"/org/freedesktop/systemd1/unit/[A-Za-z0-9_]+", value) is None
                ):
                    raise ObservationFailure("invalid_unit_object")
                self.unit_path = value
            self.completed_queries += 1
            return value

    return DiagnosticSupervisor()


def _diagnostic_recipe(provider, properties):
    expected = {
        "Id": TARGET_UNIT, "Transient": True, "Type": "exec", "User": "mgs", "Group": "mgs",
    }
    if any(
        type(properties.get(key)) is not type(value) or properties[key] != value
        for key, value in expected.items()
    ):
        raise ObservationFailure("diagnostic_target_mismatch")
    if provider._commands(properties.get("ExecStart")) != [["/usr/bin/sleep", "90"]]:
        raise ObservationFailure("diagnostic_target_mismatch")
    for key in (
        "Environment", "EnvironmentFiles", "PassEnvironment", "LoadCredential",
        "LoadCredentialEncrypted", "SetCredential", "SetCredentialEncrypted",
        "ExecCondition", "ExecStartPre", "ExecStartPost", "ExecStop", "ExecStopPost",
    ):
        if type(properties.get(key)) is not list or properties[key]:
            raise ObservationFailure("diagnostic_target_mismatch")


def _h2_result():
    result = _result()
    result.update(
        profile="H2-API", target_kind="INERT_DIAGNOSTIC",
        target_unit=TARGET_UNIT, job_api="NOT_ASSESSED",
        not_assessed=[
            "job_api", "effective_worker_and_reconciler_containment",
            "cgroup_and_caller_membership", "grant_revocation_and_worker_disappearance",
            "root_ledger_and_receipts", "installed_code_and_credentials",
            "clone_eligibility_and_recovery_readiness",
        ],
    )
    return result


def inspect_host():
    result = _h2_result()
    result["baseline"] = "NOT_OBSERVED"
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
        phase = "unit_api"
        properties = provider._properties(manager, TARGET_UNIT)
        result["checks"][phase] = True
        phase = "diagnostic_recipe"
        _diagnostic_recipe(provider, properties)
        del properties
        result["checks"][phase] = True
        phase = "manager_after"
        latest_manager = _manager_identity(provider.manager())
        result["checks"][phase] = True
        phase = "boot_after"
        latest_boot = canonical_uuid(provider.boot_id())
        result["checks"][phase] = True
        phase = "identity_continuity"
        if latest_boot != boot or latest_manager != manager or provider.completed_queries != 11:
            raise ObservationFailure("identity_or_sequence_changed")
        result["checks"][phase] = True
        result["identity_digest"] = canonical_digest({"boot": boot, "manager": manager})
        result["manager_authentication"] = {"uid": 0, "pid": 1}
        result["completed_queries"] = provider.completed_queries
        result["baseline"] = "OBSERVED"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        result["checks"][phase] = False
        result["failure"] = {
            "check": phase, "category": type(exc).__name__,
            "reason": str(exc) if isinstance(exc, ObservationFailure)
            else REASONS.get(str(exc), "observation_failed"),
        }
        if isinstance(exc, OSError) and type(exc.errno) is int:
            result["failure"]["errno"] = exc.errno
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inspect-host", action="store_true",
        help="Observe only the separately approved, already-running inert diagnostic unit",
    )
    args = parser.parse_args(argv)
    result = inspect_host() if args.inspect_host else _h2_result()
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
