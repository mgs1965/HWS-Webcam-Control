#!/usr/bin/env python3
"""Stage 8 production-clone validation adapter.

Read-only. Production execution remains disabled.
"""

from sqlite_v3_recovery_stage8_config import require_config
from sqlite_v3_recovery_stage7_clone_preflight import (
    check_clone,
)
from sqlite_v3_recovery_stage7_lock import execution_lock

EXECUTION_ENABLED = False

def prepare_clone(checkpoint_id=1, config=None):
    """Validate the approved Stage 8 clone under one lock."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Clone execution prohibited")

    if type(checkpoint_id) is not int or checkpoint_id != 1:
        raise ValueError("Unapproved checkpoint")

    config = require_config(config)
    weather = config.weather
    checkpoints = config.checkpoints
    lock = config.lock

    with execution_lock(lock) as lease:
        result = check_clone(
            weather,
            checkpoints,
            checkpoint_id,
        )

        eligibility = result["eligibility"]

        if (
            eligibility["station"] != 0
            or eligibility["sensor"] != "th0temp"
            or eligibility["missing"] != 1
            or eligibility["status"] != "PENDING"
        ):
            raise RuntimeError("Unexpected checkpoint identity")

        if result["execution_enabled"] is not False:
            raise RuntimeError("Unsafe clone preflight")

        lease.require_active()

        return {
            "checkpoint_id": checkpoint_id,
            "station": eligibility["station"],
            "sensor": eligibility["sensor"],
            "hour": eligibility["hour"],
            "missing": eligibility["missing"],
            "execution_enabled": False,
            "mode": "STAGE8_CLONE_VALIDATION_ONLY",
        }
