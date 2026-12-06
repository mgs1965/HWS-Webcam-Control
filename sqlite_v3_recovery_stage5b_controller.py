#!/usr/bin/env python3
"""HWS Stage 5B clone-only controller preflight."""

import argparse
import sqlite3
import sys

from sqlite_v3_recovery_stage5b_config import (
    WEATHER, CHECKPOINTS, validate
)

import sqlite_v3_recovery_execute_guarded as guarded
import sqlite_v3_recovery_retry as retry
import sqlite_v3_recovery_interrupted as interrupted
import sqlite_v3_recovery_resume as resume
import sqlite_v3_recovery_batch_correlation as correlation


def configure_stage5b():
    """Configure clone-only Stage 5B database identities."""

    weather, checkpoints = validate()

    guarded.WEATHER = weather
    guarded.CHECKPOINTS = checkpoints

    retry.DB_PATH = checkpoints

    interrupted.WEATHER = weather
    interrupted.CHECKPOINTS = checkpoints

    resume.WEATHER = weather
    resume.CHECKPOINTS = checkpoints

    correlation.DB = weather

    # The guarded controller dynamically loads retry.
    # Configure the loaded module before any connection.
    original_loader = guarded.load_module

    def stage5b_loader(path, name):
        module = original_loader(path, name)

        if path.resolve() == guarded.RETRY.resolve():
            module.DB_PATH = checkpoints

        return module

    guarded.load_module = stage5b_loader

    return weather, checkpoints


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True
    )
    parser.add_argument(
        "--station",
        type=int,
        required=True
    )
    parser.add_argument(
        "--sensor",
        required=True
    )
    parser.add_argument(
        "--hour",
        type=int,
        required=True
    )
    parser.add_argument(
        "--missing",
        type=int,
        required=True
    )

    parser.add_argument(
        "--execute",
        action="store_true"
    )

    parser.add_argument(
        "--confirm-clone-execution",
        action="store_true"
    )

    args = parser.parse_args()

    if args.confirm_clone_execution and not args.execute:
        parser.error(
            "--confirm-clone-execution requires --execute"
        )

    if args.execute and not args.confirm_clone_execution:
        parser.error(
            "Execution requires --confirm-clone-execution"
        )

    if args.checkpoint <= 0:
        parser.error("Checkpoint ID must be positive")

    configure_stage5b()

    station, code, hour, sensor_id, missing = (
        guarded.preflight(args.checkpoint)
    )

    actual = (
        station,
        code,
        hour,
        missing
    )

    expected = (
        args.station,
        args.sensor,
        args.hour,
        args.missing
    )

    if actual != expected:
        raise RuntimeError(
            "Checkpoint identity mismatch: execution prohibited"
        )

    print("===== STAGE 5B CONTROLLER PREFLIGHT =====")
    print("Mode: READ ONLY")
    print("Checkpoint:", args.checkpoint)
    print("Station:", station)
    print("Sensor:", code)
    print("Hour:", hour)
    print("Sensor ID:", sensor_id)
    print("Missing:", missing)
    print("Weather:", WEATHER)
    print("Checkpoints:", CHECKPOINTS)
    print()
    print("PASS: Stage 5B checkpoint preflight")

    if args.execute:
        # Recheck identity whenever the guarded controller
        # performs its own preflight.
        original_preflight = guarded.preflight

        def checked_preflight(checkpoint_id):
            if checkpoint_id != args.checkpoint:
                raise RuntimeError(
                    "Unexpected checkpoint ID"
                )

            result = original_preflight(checkpoint_id)

            actual = (
                result[0],
                result[1],
                result[2],
                result[4],
            )

            if actual != expected:
                raise RuntimeError(
                    "Checkpoint identity changed"
                )

            return result

        guarded.preflight = checked_preflight

        # Enforce identity inside the atomic write transaction.
        original_start = guarded.start_atomic

        def checked_start_atomic(
            db,
            checkpoint_id,
            starting_batch_id,
        ):
            if checkpoint_id != args.checkpoint:
                raise RuntimeError(
                    "Unexpected atomic checkpoint ID"
                )

            return original_start(
                db,
                checkpoint_id=checkpoint_id,
                starting_batch_id=starting_batch_id,
                expected_identity=expected,
            )

        guarded.start_atomic = checked_start_atomic

        original_argv = sys.argv

        try:
            sys.argv = [
                str(guarded.__file__),
                "--checkpoint",
                str(args.checkpoint),
                "--execute",
            ]

            guarded.main()

        finally:
            sys.argv = original_argv
            guarded.preflight = original_preflight
            guarded.start_atomic = original_start

        return
    print("No recovery executed")
    print("No database changes")


if __name__ == "__main__":
    main()
