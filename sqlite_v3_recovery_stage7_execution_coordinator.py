#!/usr/bin/env python3
"""Stage 7 controlled recovery execution coordinator.

Initial fail-closed implementation.
Clone-only development.
No recovery execution or database modifications.
"""

import argparse
from pathlib import Path

PRODUCTION_WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

PRODUCTION_CHECKPOINTS = Path(
    "/mnt/weathercam/data/hws_recovery_checkpoints.db"
)

EXECUTION_ENABLED = False


def same_database(first, second):
    first = Path(first).resolve()
    second = Path(second).resolve()

    if first == second:
        return True

    if first.exists() and second.exists():
        return first.samefile(second)

    return False


def validate_paths(weather_path, checkpoint_path):
    """Reject production databases and conflicting identities."""

    weather = Path(weather_path).resolve()
    checkpoints = Path(checkpoint_path).resolve()

    protected = (
        PRODUCTION_WEATHER,
        PRODUCTION_CHECKPOINTS,
    )

    for candidate in (weather, checkpoints):
        if any(
            same_database(candidate, production)
            for production in protected
        ):
            raise RuntimeError(
                "Production database prohibited"
            )

    if same_database(weather, checkpoints):
        raise RuntimeError(
            "Weather and checkpoint databases must differ"
        )

    if not weather.is_file():
        raise RuntimeError("Weather clone missing")

    if not checkpoints.is_file():
        raise RuntimeError("Checkpoint clone missing")

    return weather, checkpoints


def prepare(
    weather_path,
    checkpoint_path,
    checkpoint_id,
    execute=False,
):
    """Validate configuration without executing recovery."""

    if (
        not isinstance(checkpoint_id, int)
        or isinstance(checkpoint_id, bool)
        or checkpoint_id <= 0
    ):
        raise ValueError("Invalid checkpoint ID")

    if execute is not False:
        raise RuntimeError(
            "Stage 7 recovery execution is disabled"
        )

    if EXECUTION_ENABLED:
        raise RuntimeError(
            "Unexpected execution enablement"
        )

    weather, checkpoints = validate_paths(
        weather_path,
        checkpoint_path,
    )

    from sqlite_v3_recovery_stage7_preflight import (
        check as checkpoint_preflight,
    )

    eligibility = checkpoint_preflight(
        weather,
        checkpoints,
        checkpoint_id,
    )

    from sqlite_v3_recovery_stage7_weather_preflight import (
        check as weather_preflight,
    )

    weather_validation = weather_preflight(
        weather,
        checkpoints,
        eligibility,
    )

    return {
        "checkpoint_id": checkpoint_id,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "eligibility": eligibility,
        "weather_validation": weather_validation,
        "execution_enabled": False,
        "mode": "CLONE_ONLY_PREPARATION",
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--weather",
        required=True,
    )

    parser.add_argument(
        "--checkpoints",
        required=True,
    )

    parser.add_argument(
        "--checkpoint",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--execute",
        action="store_true",
    )

    args = parser.parse_args()

    result = prepare(
        args.weather,
        args.checkpoints,
        args.checkpoint,
        execute=args.execute,
    )

    print("===== STAGE 7 EXECUTION COORDINATOR =====")
    print("Mode:", result["mode"])
    print("Checkpoint:", result["checkpoint_id"])
    print("Weather:", result["weather"])
    print("Checkpoints:", result["checkpoints"])
    print("Recovery execution: DISABLED")
    print("No database changes")
    print("No Meteobridge requests")


if __name__ == "__main__":
    main()
