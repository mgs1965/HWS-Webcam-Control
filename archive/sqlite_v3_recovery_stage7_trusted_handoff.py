#!/usr/bin/env python3
"""Stage 7 trusted clone-only recovery handoff.

Read-only preparation. No subprocess or database writes.
"""

from sqlite_v3_recovery_stage7_execution_coordinator import (
    prepare,
)
from sqlite_v3_recovery_stage7_handoff import (
    build_handoff,
)


def prepare_trusted_handoff(
    weather_path,
    checkpoint_path,
    checkpoint_id,
):
    """Build a handoff from freshly validated preflight evidence."""

    preparation = prepare(
        weather_path,
        checkpoint_path,
        checkpoint_id,
        execute=False,
    )

    handoff = build_handoff(preparation)

    if handoff["checkpoint_id"] != checkpoint_id:
        raise RuntimeError("Checkpoint identity changed")

    if handoff["weather"] != preparation["weather"]:
        raise RuntimeError("Weather database identity changed")

    if handoff["checkpoints"] != preparation["checkpoints"]:
        raise RuntimeError("Checkpoint database identity changed")

    if handoff["execution_enabled"] is not False:
        raise RuntimeError("Execution unexpectedly enabled")

    command = handoff["command"]

    if "--commit" in command:
        raise RuntimeError("Commit flag prohibited")

    if command.count("--db") != 1:
        raise RuntimeError("Invalid database argument")

    if command.count("--only") != 1:
        raise RuntimeError("Invalid sensor argument")

    return {
        "preparation": preparation,
        "handoff": handoff,
        "execution_enabled": False,
    }
