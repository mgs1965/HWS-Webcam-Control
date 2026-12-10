#!/usr/bin/env python3
"""Guarded entrypoint for an explicitly approved Stage 8 service instance."""

import argparse
import sys

from sqlite_v3_recovery_stage8_config import RehearsalConfig
from sqlite_v3_recovery_stage8_service_authorisation import (
    read_service_authorisation,
)
from sqlite_v3_recovery_stage8_guarded_handoff import validate_stage8_service_boundary
from sqlite_v3_recovery_stage8_subprocess import validate_engine_lock


def prepare_service(rehearsal_base, authorisation_id, lock_path):
    """Bind immutable unit arguments to the systemd credential before activation."""
    approved_base, approved_id = read_service_authorisation()
    if str(rehearsal_base) != str(approved_base):
        raise RuntimeError("Service rehearsal directory does not match authorisation")
    if authorisation_id != approved_id:
        raise RuntimeError("Service authorisation UUID does not match credential")
    config = RehearsalConfig(approved_base, approved_id)
    if str(lock_path) != str(config.lock):
        raise RuntimeError("Service execution lock does not match approved rehearsal")
    boundary = validate_stage8_service_boundary(config)
    if boundary["authorised"] is not True or boundary["execution_enabled"] is not False:
        raise RuntimeError("Invalid Stage 8 service authorisation boundary")
    validate_engine_lock()
    return config


def execute_service(rehearsal_base, authorisation_id, lock_path):
    config = prepare_service(rehearsal_base, authorisation_id, lock_path)
    from sqlite_v3_recovery_stage8_lifecycle import execute_single_use_stage8

    return execute_single_use_stage8(config)


def prepare_reconciliation(rehearsal_base, authorisation_id, lock_path, operation_id):
    from sqlite_v3_recovery_stage8_service_authorisation import read_service_reconciliation_grant

    grant = read_service_reconciliation_grant()
    if (rehearsal_base, authorisation_id, operation_id) != (
        grant.base, grant.execution_id, grant.operation_id,
    ):
        raise RuntimeError("Reconciliation CLI/credential target mismatch")
    config = RehearsalConfig(grant.base, grant.execution_id)
    if lock_path != str(config.lock) or config._identities != grant.identities:
        raise RuntimeError("Reconciliation lock/identities do not match credential")
    return config, grant


def reconciliation_preflight(rehearsal_base, authorisation_id, lock_path, operation_id):
    import sqlite_v3_recovery_stage8_authorisation as root_authorisation
    from sqlite_v3_recovery_stage8_authorisation import (
        burn_reconciliation_grant, check_root_reconciliation_grant,
    )
    from sqlite_v3_recovery_stage8_config import reconciliation_code_digest
    from sqlite_v3_recovery_stage8_subprocess import supervisor

    if root_authorisation.os.geteuid() != 0:
        raise RuntimeError("Root reconciliation preflight required")
    config, grant = prepare_reconciliation(
        rehearsal_base, authorisation_id, lock_path, operation_id,
    )
    check_root_reconciliation_grant(grant)
    state = supervisor(config).self_snapshot(
        f"hws-stage8-reconcile-{grant.operation_id}.service", base=grant.base, grant=grant,
    )
    burn_reconciliation_grant(
        grant, invocation_id=state.invocation_id, boot_id=state.boot_id,
        code_digest=reconciliation_code_digest(), launch_digest=state.launch_digest,
    )
    return {"status": "CONSUMED"}


def execute_reconciliation(rehearsal_base, authorisation_id, lock_path, operation_id):
    from sqlite_v3_recovery_stage7_lock import execution_lock
    from sqlite_v3_recovery_stage8_lifecycle import reconcile_only

    config, grant = prepare_reconciliation(
        rehearsal_base, authorisation_id, lock_path, operation_id,
    )
    with execution_lock(config.lock) as lease:
        return reconcile_only(config, lease, config.lock, grant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rehearsal-base", required=True)
    parser.add_argument("--authorisation-id", required=True)
    parser.add_argument("--lock-path", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--reconcile-only", action="store_true")
    modes.add_argument("--reconciliation-preflight", action="store_true")
    parser.add_argument("--operation-id")
    args = parser.parse_args(argv)
    try:
        if args.reconcile_only or args.reconciliation_preflight:
            if not args.operation_id:
                raise ValueError("Reconciliation operation UUID required")
            entrypoint = reconciliation_preflight if args.reconciliation_preflight else execute_reconciliation
            result = entrypoint(
                args.rehearsal_base, args.authorisation_id, args.lock_path, args.operation_id,
            )
        else:
            if args.operation_id:
                raise ValueError("Reconciliation operation cannot authorise execution")
            result = execute_service(
                args.rehearsal_base, args.authorisation_id, args.lock_path,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Stage 8 service refused: {exc}", file=sys.stderr)
        return 1
    label = "reconciliation" if args.reconcile_only or args.reconciliation_preflight else "clone recovery"
    print(f"Stage 8 {label}: {result['status']}")
    return 0 if result["status"] in ("COMPLETE", "CONSUMED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
