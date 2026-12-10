#!/usr/bin/env python3
"""HWS Stage 5B clone-only recovery configuration."""

from pathlib import Path

BASE = Path("/mnt/weathercam/meteobridge-analysis")

WEATHER = BASE / "outage-recovery-v2-test-20261205.db"

CHECKPOINTS = (
    BASE / "outage-recovery-checkpoints-stage5b-test.db"
)

PRODUCTION = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)


def validate():
    """Reject missing or production database paths."""

    weather = WEATHER.resolve()
    checkpoints = CHECKPOINTS.resolve()
    production = PRODUCTION.resolve()

    if weather == production:
        raise RuntimeError("Production weather DB prohibited")

    if checkpoints == production:
        raise RuntimeError("Production checkpoint DB prohibited")

    if weather == checkpoints:
        raise RuntimeError("Weather and checkpoint DBs must differ")

    if not WEATHER.is_file():
        raise RuntimeError("Weather clone missing")

    if not CHECKPOINTS.is_file():
        raise RuntimeError("Checkpoint database missing")

    return weather, checkpoints
