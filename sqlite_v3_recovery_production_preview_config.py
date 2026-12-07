#!/usr/bin/env python3
"""HWS production recovery preview configuration.

Read-only planning only. Recovery execution prohibited.
"""

from pathlib import Path

PRODUCTION_WEATHER = Path(
    "/mnt/weathercam/data/harpenden_weather.db"
)

ANALYSIS = Path(
    "/mnt/weathercam/meteobridge-analysis"
)

MAX_REQUESTS = 10
RECOVERY_EXECUTION_ENABLED = False


def validate():
    """Validate production-preview configuration."""

    weather = PRODUCTION_WEATHER.resolve()

    if not PRODUCTION_WEATHER.is_file():
        raise RuntimeError("Production weather database missing")

    if not weather.is_file():
        raise RuntimeError("Invalid production database")

    if RECOVERY_EXECUTION_ENABLED:
        raise RuntimeError(
            "Production recovery execution prohibited"
        )

    return weather
