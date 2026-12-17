import html
from datetime import datetime, timezone
from urllib.error import URLError

import pytest

from hws_multi_source.meteobridge_history import HistoryCheck, check_minute

HOUR = 1_800_000_000
MINUTE = HOUR + 17 * 60
CODE = 'th1!0temp'


def record(epoch=MINUTE, values=(12500, 12000, 13000), code=CODE):
    clock = datetime.fromtimestamp(epoch, timezone.utc).strftime('%H:%M')
    return f"edit('{code}','{clock}',{epoch},'',0,'val',{','.join(map(str, values))},1)"


def test_history_check_requests_one_hour_and_defers_exact_value_to_backfill():
    def fetch(code, hour):
        assert (code, hour) == (CODE, HOUR)
        return html.escape(record(MINUTE - 60) + '\n' + record())

    assert check_minute(CODE, MINUTE, fetch) == HistoryCheck('defer_to_backfill', 'usable_value', 12.5, 12, 13)


def test_explicit_missing_sentinel_flags_review_without_authorizing_fill():
    missing = record(values=(-999999,) * 3)
    response = '\n'.join([record(MINUTE - 60), missing, missing.replace("'val'", "'minval'"),
                          missing.replace("'val'", "'maxval'")])
    assert check_minute(CODE, MINUTE, lambda *_: response) == HistoryCheck('review_gap', 'explicit_missing_value')


@pytest.mark.parametrize(('code', 'raw', 'value'), [
    ('th2!0temp', 12500, 12.5),
    ('th2!0hum', 91000, 91),
    ('thb2!0press', 996000, 996),
    ('sol2!0rad', 135000, 135),
    ('uv2!0index', 1000, 1),
])
def test_tempest_history_uses_exact_station_selector_and_native_scale(code, raw, value):
    def fetch(selector, hour):
        assert (selector, hour) == (code, HOUR)
        return '\n'.join([record(values=(raw,) * 3, code=code),
                          record(MINUTE + 60, values=(-999999,) * 3, code=code)])

    assert check_minute(code, MINUTE, fetch) == HistoryCheck('defer_to_backfill', 'usable_value', value, value, value)
    assert check_minute(code, MINUTE + 60, fetch) == HistoryCheck('review_gap', 'explicit_missing_value')


@pytest.mark.parametrize(('response', 'reason'), [
    ('<html>Login required</html>', 'target_minute_not_confirmed'),
    (record(MINUTE - 60), 'target_minute_not_confirmed'),
    (record(code='th0temp'), 'target_minute_not_confirmed'),
    (record() + '\n' + record(), 'ambiguous_sensor_hour'),
    (record() + '\n' + record(values=(-999999,) * 3).replace("'val'", "'maxval'"),
     'conflicting_target_fields'),
    (record() + '\n' + record(HOUR + 3600), 'ambiguous_sensor_hour'),
    (record().replace("'val',", "'val',oops,"), 'malformed_sensor_record'),
    (record(values=(-999999, 12000, 13000)), 'partial_missing_value'),
    (record(values=(90000, 12000, 95000)), 'invalid_value_or_extrema'),
])
def test_ambiguous_history_leaves_gap_untouched(response, reason):
    assert check_minute(CODE, MINUTE, lambda *_: response) == HistoryCheck('leave_untouched', reason)


def test_request_failure_leaves_gap_untouched_without_exposing_request_details():
    def fetch(*_):
        raise URLError('private device details')

    assert check_minute(CODE, MINUTE, fetch) == HistoryCheck('leave_untouched', 'history_request_failed')


def test_rejects_unapproved_sensor_or_unaligned_minute_without_request():
    def fetch(*_):
        pytest.fail('No request should be made')

    for code, minute in (('rain1!1rate', MINUTE), (CODE, MINUTE + 1)):
        with pytest.raises(ValueError, match='supported history sensor'):
            check_minute(code, minute, fetch)
