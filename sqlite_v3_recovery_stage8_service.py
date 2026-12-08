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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rehearsal-base", required=True)
    parser.add_argument("--authorisation-id", required=True)
    parser.add_argument("--lock-path", required=True)
    args = parser.parse_args(argv)
    try:
        result = execute_service(
            args.rehearsal_base, args.authorisation_id, args.lock_path,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Stage 8 service refused: {exc}", file=sys.stderr)
        return 1
    print(f"Stage 8 clone recovery: {result['status']}")
    return 0 if result["status"] == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
