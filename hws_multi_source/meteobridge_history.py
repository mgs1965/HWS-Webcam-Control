"""Check one Meteobridge sensor-minute without authorizing or performing a write."""

import html
import http.client
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from recover_live_meteobridge_minutes_v2 import METEOBRIDGE_INVALID_RAW, SENSORS, convert_raw

ECOWITT_BOUNDS = {'th1!0temp': (-60, 60), 'th1!0hum': (0, 100), 'thb1!0press': (800, 1150)}
TEMPEST_BOUNDS = {
    'th2!0temp': (-60, 60), 'th2!0hum': (0, 100), 'thb2!0press': (800, 1150),
    'sol2!0rad': (0, 1800), 'uv2!0index': (0, 20),
}
HISTORY_BOUNDS = ECOWITT_BOUNDS | TEMPEST_BOUNDS
SELECTORS = {code: (selector, scale) for selector, station, code, scale in SENSORS
             if (station == 1 and code in ECOWITT_BOUNDS) or (station == 2 and code in TEMPEST_BOUNDS)}
MAX_RESPONSE = 2 * 1024 * 1024


@dataclass(frozen=True)
class HistoryCheck:
    decision: Literal['defer_to_backfill', 'review_gap', 'leave_untouched']
    reason: str
    value: float | None = None
    min_value: float | None = None
    max_value: float | None = None


def check_minute(code: str, minute: int, fetch_hour: Callable[[str, int], str]) -> HistoryCheck:
    """Use an injected read-only history fetcher. Omitted rows are not proof of absence."""
    if code not in SELECTORS or type(minute) is not int or minute < 0 or minute % 60:
        raise ValueError('Expected a supported history sensor and an aligned UTC epoch minute')
    datetime.fromtimestamp(minute, timezone.utc)
    hour = minute // 3600 * 3600
    selector, scale = SELECTORS[code]
    try:
        response = fetch_hour(selector, hour)
    except (OSError, http.client.HTTPException):
        return HistoryCheck('leave_untouched', 'history_request_failed')
    if (not isinstance(response, str) or not response or len(response) >= MAX_RESPONSE
            or '\ufffd' in response):
        return HistoryCheck('leave_untouched', 'empty_truncated_or_invalid_response')

    prefix = re.compile(rf"""\bedit\s*\(\s*['"]{re.escape(selector)}['"]""")
    record = re.compile(
        rf"edit\('{re.escape(selector)}','([0-9]{{2}}:[0-9]{{2}})',"
        r"([0-9]{1,12}),'[^']*',[0-9]+,'(val|minval|maxval)',"
        r"(-?[0-9]{1,12}),(-?[0-9]{1,12}),(-?[0-9]{1,12}),[0-9]+\)"
    )
    body = html.unescape(response)
    seen = {}
    for candidate in prefix.finditer(body):
        match = record.match(body, candidate.start())
        if not match:
            return HistoryCheck('leave_untouched', 'malformed_sensor_record')
        clock, epoch, field, *raw = match.groups()
        epoch = int(epoch)
        key = (epoch, field)
        if (not hour <= epoch < hour + 3600 or epoch % 60
                or clock != datetime.fromtimestamp(epoch, timezone.utc).strftime('%H:%M')
                or key in seen):
            return HistoryCheck('leave_untouched', 'ambiguous_sensor_hour')
        seen[key] = raw

    raw = seen.get((minute, 'val'))
    if raw is None:
        return HistoryCheck('leave_untouched', 'target_minute_not_confirmed')
    if any(seen.get((minute, field), raw) != raw for field in ('minval', 'maxval')):
        return HistoryCheck('leave_untouched', 'conflicting_target_fields')
    if all(int(item) == METEOBRIDGE_INVALID_RAW for item in raw):
        return HistoryCheck('review_gap', 'explicit_missing_value')
    fields = [convert_raw(item, scale) for item in raw]
    if any(invalid for _, invalid in fields):
        return HistoryCheck('leave_untouched', 'partial_missing_value')
    value, minimum, maximum = (value for value, _ in fields)
    low, high = HISTORY_BOUNDS[code]
    if not low <= minimum <= value <= maximum <= high:
        return HistoryCheck('leave_untouched', 'invalid_value_or_extrema')
    return HistoryCheck('defer_to_backfill', 'usable_value', value, minimum, maximum)
