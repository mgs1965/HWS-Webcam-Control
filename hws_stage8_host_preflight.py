#!/usr/bin/env python3
"""Source-only operator H1 observation; never grants operational permission."""

import argparse
import json
import os
import re


NOT_ASSESSED = (
    "unit_service_and_job_api_contracts",
    "effective_worker_and_reconciler_containment",
    "execution_grant_revocation_and_instance_jobs",
    "root_ledger_generation_receipts_and_durability",
    "installed_code_credentials_and_transient_unit",
    "worker_disappearance_and_rehearsal_eligibility",
)

REASONS = {
    "Unprivileged H1 observation required": "unprivileged_caller_required",
    "Observation identity changed": "identity_changed",
    "Read-only system-bus observation failed": "system_bus_query_failed",
    "Unsupported busctl JSON response": "busctl_json_contract_unsupported",
    "Regular trusted busctl executable required": "untrusted_busctl",
    "Symlinked reconciliation ledger prohibited": "symlinked_trust_ancestor",
    "Untrusted reconciliation ledger ancestor": "untrusted_trust_ancestor",
    "Invalid system manager bus identity": "invalid_manager_identity",
    "System manager is not root PID 1": "manager_not_root_pid1",
    "Unified cgroup-v2 filesystem required": "cgroup_v2_required",
    "Untrusted cgroup filesystem path": "untrusted_cgroup_root",
    "Delegated or writable cgroup prohibited": "untrusted_cgroup_descendant",
    "Cgroup identity/events changed or unsupported": "cgroup_identity_or_events_invalid",
    "Invalid cgroup identity or hierarchical events": "invalid_cgroup_observation",
}


def _result():
    return {
        "version": 1,
        "profile": "H1",
        "decision": "REVIEW",
        "baseline": "NOT_REQUESTED",
        "operational_ready": False,
        "activation_authorised": False,
        "restore_authorised": False,
        "fixture": False,
        "checks": {},
        "identity_digest": None,
        "cgroup_digest": None,
        "failure": None,
        "not_assessed": list(NOT_ASSESSED),
    }


def _manager_identity(value):
    if (
        type(value) is not tuple or len(value) != 2
        or type(value[0]) is not str or re.fullmatch("[0-9a-f]{32}", value[0]) is None
        or type(value[1]) is not str or re.fullmatch(r":[0-9]+\.[0-9]+", value[1]) is None
    ):
        raise ValueError("Invalid manager identity")
    return value


def inspect_host():
    """Perform only the approved five-step H1 observation, without retries."""
    result = _result()
    result["baseline"] = "NOT_OBSERVED"
    phase = "caller_identity"
    try:
        uid = os.geteuid()
        if type(uid) is not int or uid <= 0:
            raise RuntimeError("Unprivileged H1 observation required")
        result["checks"][phase] = True
        phase = "adapter"
        from sqlite_v3_recovery_stage8_authorisation import canonical_digest, canonical_uuid
        from sqlite_v3_recovery_stage8_subprocess import SystemdSupervisor

        provider = SystemdSupervisor()
        if type(provider.fixture) is not bool:
            raise ValueError("Explicit observation backend required")
        result["fixture"] = provider.fixture
        phase = "boot_before"
        boot = canonical_uuid(provider.boot_id())
        result["checks"][phase] = True
        phase = "manager_before"
        manager = _manager_identity(provider.manager())
        result["checks"][phase] = True
        phase = "cgroup_v2"
        identity, populated = provider._cgroup("/system.slice")
        if (
            type(identity) is not tuple or len(identity) != 2
            or any(type(n) is not int or n <= 0 for n in identity)
            or type(populated) is not int or populated not in (0, 1)
        ):
            raise ValueError("Invalid cgroup identity or hierarchical events")
        result["checks"][phase] = True
        phase = "manager_after"
        latest_manager = _manager_identity(provider.manager())
        result["checks"][phase] = True
        phase = "boot_after"
        latest_boot = canonical_uuid(provider.boot_id())
        result["checks"][phase] = True
        phase = "identity_continuity"
        if latest_boot != boot or latest_manager != manager:
            raise RuntimeError("Observation identity changed")
        result["checks"][phase] = True
        result["identity_digest"] = canonical_digest({"boot": boot, "manager": manager})
        result["cgroup_digest"] = canonical_digest({
            "identity": identity, "populated": populated,
        })
        result["manager_authentication"] = {"uid": 0, "pid": 1}
        result["baseline"] = "OBSERVED"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        result["checks"][phase] = False
        result["failure"] = {
            "check": phase,
            "category": type(exc).__name__,
            "reason": REASONS.get(str(exc), "observation_failed"),
        }
        if isinstance(exc, OSError) and type(exc.errno) is int:
            result["failure"]["errno"] = exc.errno
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inspect-host", action="store_true",
        help="Perform the separately approved, partial read-only H1 observation",
    )
    args = parser.parse_args(argv)
    result = inspect_host() if args.inspect_host else _result()
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
