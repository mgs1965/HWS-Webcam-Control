"""Summarize the bounded Tempest and Ecowitt pilot without writing either database."""

import argparse
import json
import math
import sqlite3
import time
from bisect import bisect_left
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from .ecowitt import canonical_value
from .selection import Policy
from .shadow import Crosswalk, LIVE_SOURCE, MAX_MINUTES, PROFILES, Rule, compare_window
from .staging import APPLICATION_ID, SCHEMA_VERSION, Staging

ECOWITT = {
    'th1!0temp': ('air_temperature', 'degC', 'degC', .5),
    'th1!0hum': ('relative_humidity', 'percent', '%', 3),
    'thb1!0press': ('station_pressure', 'hPa', 'hPa', 1),
    'sol1!0rad': ('solar_radiation', 'W/m2', 'W/m2', 30),
    'uv1!0index': ('uv_index', 'index', 'index', 1),
}
SETTLE_SECONDS = 180
BACKFILL_SAFE_LAG_SECONDS = 3 * 3600  # Deployed simplified backfill, verified 2026-12-15.
ECOWITT_REPLAY_METRICS = {'air_temperature', 'relative_humidity', 'station_pressure'}
OUTAGE_MINUTES = (1, 5, 30)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def open_readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    db.execute('PRAGMA query_only=ON')
    return db


def nearest_index(times, when):
    pos = bisect_left(times, when)
    return min(range(max(0, pos - 1), min(len(times), pos + 1)),
               key=lambda i: (abs(times[i] - when), times[i]), default=None)


def cadence(times, start, end):
    gaps = [right - left for left, right in zip(times, times[1:])]
    return {'count': len(times), 'first_utc': stamp(times[0]) if times else None,
            'last_utc': stamp(times[-1]) if times else None,
            'unobserved_start_seconds': times[0] - start if times else None,
            'unobserved_end_seconds': end - times[-1] if times else None,
            'median_gap_seconds': median(gaps) if gaps else None,
            'max_gap_seconds': max(gaps) if gaps else None}


def raw_minutes(db, sid, start, end):
    return {minute: bool(pending) for minute, pending in db.execute(
        """SELECT source_epoch/60*60, MAX(finalized=0) FROM hws_direct_raw_sample
           WHERE sensor_id=? AND source_epoch>=? AND source_epoch<? GROUP BY 1""",
        (sid, start, end),
    )}


def tempest_summary(v3_path, store, crosswalk, start, end, now):
    results = {}
    for code, profile in PROFILES.items():
        rule = Rule(code, code, Policy(('meteobridge', 'tempest'), 180, profile[3]), crosswalk)
        coverage, exclusions = Counter(), Counter()
        gap = Counter(canonical_missing_pending_finalization=0,
                      tempest_selected_but_meteobridge_raw_present=0,
                      no_raw_or_canonical_tempest_would_fill=0,
                      no_raw_tempest_existing_canonical_preserved=0)
        statuses = set()
        for left in range(start, end, MAX_MINUTES * 60):
            right = min(end, left + MAX_MINUTES * 60)
            report = compare_window(v3_path, store, rule, left, right, now)
            coverage.update(report['coverage'])
            exclusions.update(report['excluded_samples'])
            statuses.add(report['tempest_status'])
            for row in report['minutes']:
                missing = row['canonical'] is None
                if missing and row['meteobridge_raw_pending']:
                    gap['canonical_missing_pending_finalization'] += 1
                if row['selected'] != 'tempest':
                    continue
                if row['meteobridge_raw_present']:
                    gap['tempest_selected_but_meteobridge_raw_present'] += 1
                elif missing:
                    gap['no_raw_or_canonical_tempest_would_fill'] += 1
                else:
                    gap['no_raw_tempest_existing_canonical_preserved'] += 1
        results[code] = {'coverage': dict(coverage), 'excluded_samples': dict(exclusions),
                         'staging_statuses': sorted(statuses), 'gap_classes': dict(gap),
                         'both_within_tolerance': coverage['both_sources'] - coverage['disagreements']}
    return results


def outage_replay(canonical, errors, tolerance):
    measured = sorted(minute for minute, value in canonical.items() if value is not None)
    results = {}
    for length in OUTAGE_MINUTES:
        windows = Counter(scored_windows=0, fully_covered=0, fully_within_tolerance=0,
                          estimate_minutes=0, within_tolerance_minutes=0)
        for i in range(len(measured) - length + 1):
            first, last = measured[i], measured[i + length - 1]
            if last - first != (length - 1) * 60:
                continue
            estimates = [errors[m] for m in range(first, last + 60, 60) if m in errors]
            within = sum(error <= tolerance for error in estimates)
            windows['scored_windows'] += 1
            windows['fully_covered'] += len(estimates) == length
            windows['fully_within_tolerance'] += within == length
            windows['estimate_minutes'] += len(estimates)
            windows['within_tolerance_minutes'] += within
        results[str(length)] = dict(windows)
    return results


def backfill_evidence(v3, sid, code, canonical, raw, replay, start, end, now):
    ledger_available = v3.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='hws_backfill_hour_attempt'"
    ).fetchone() is not None
    attempts = dict()
    if ledger_available:
        attempts = {hour: (attempted, inserted) for hour, attempted, inserted in v3.execute(
            """SELECT hour_utc,attempted_at,rows_inserted FROM hws_backfill_hour_attempt
               WHERE sensor_id=? AND hour_utc>=? AND hour_utc<?""",
            (sid, start // 3600 * 3600, end))}
    now_cutoff = (now - BACKFILL_SAFE_LAG_SECONDS) // 3600 * 3600
    estimates = {row['minute_utc'] for row in replay['rules']['spread_poll_median']['minutes']}
    counts = Counter()
    details = []
    for minute in range(start, end, 60):
        if minute in canonical:
            continue
        hour = minute // 3600 * 3600
        eligible_at = hour + 3600 + BACKFILL_SAFE_LAG_SECONDS
        attempted, inserted = attempts.get(hour, (None, None))
        if minute in raw:
            state = 'raw_pending_finalization' if raw[minute] else 'finalized_raw_without_canonical'
        elif hour + 3600 > now_cutoff:
            state = 'not_yet_eligible'
        elif not ledger_available:
            state = 'attempt_ledger_unavailable'
        elif attempted is None:
            state = 'no_recorded_attempt'
        elif not eligible_at <= attempted <= now or inserted is None or inserted < 0:
            state = 'invalid_attempt_evidence'
        elif inserted > 0:
            state = 'sensor_hour_queried_some_rows_recovered'
        elif code == 'th1!0temp':
            # This is the only station 1 core channel; it precedes station-offline skips.
            state = 'core_sensor_hour_queried_zero_rows_inserted'
        else:
            state = 'zero_rows_inserted_query_or_offline_skip'
        counts[state] += 1
        details.append({'minute_utc': minute, 'state': state, 'eligible_at_utc': eligible_at,
                        'attempted_at_utc': attempted, 'hour_rows_inserted': inserted,
                        'median_estimate_available': minute in estimates})
    return {'mode': 'evidence_only_no_promotion', 'attempt_ledger_available': ledger_available,
            'counts': dict(counts), 'minutes': details}


def poll_times_cover_minute(minute, times):
    if (type(minute) is not int or minute < 0 or minute % 60 or len(times) < 4
            or any(type(t) is not int for t in times) or list(times) != sorted(set(times))):
        return False
    if not minute <= times[0] < times[-1] < minute + 60:
        return False
    edges = [minute, *times, minute + 60]
    return max(b - a for a, b in zip(edges, edges[1:])) <= 20


def ecowitt_replay(polls, canonical, raw, start, end, tolerance):
    by_minute = {}
    for received, value in polls:
        by_minute.setdefault(received // 60 * 60, {}).setdefault(received, []).append(value)
    rules = {'minute_start_poll': [], 'spread_poll_median': []}
    for minute in range(start, end, 60):
        # Repeated or conflicting receptions in the same second cannot inflate coverage.
        readings = [(t, values[0]) for t, values in sorted(by_minute.get(minute, {}).items())
                    if len(set(values)) == 1]
        if not readings:
            continue
        if readings[0][0] - minute <= 10:
            rules['minute_start_poll'].append((minute, readings[:1]))
        times = [t for t, _ in readings]
        if poll_times_cover_minute(minute, times):
            rules['spread_poll_median'].append((minute, readings))

    summary = {}
    for name, estimates in rules.items():
        details, errors = [], []
        counts = Counter(scored=0, within_tolerance=0, outside_tolerance=0,
                         existing_unscored=0, raw_present_without_canonical=0,
                         missing_raw_and_canonical=0)
        for minute, readings in estimates:
            value = median(v for _, v in readings)
            error = None
            if minute in canonical:
                reference = canonical[minute]
                if reference is None:
                    status = 'existing_unscored'
                else:
                    error = value - reference
                    errors.append(abs(error))
                    counts['scored'] += 1
                    status = 'within_tolerance' if abs(error) <= tolerance else 'outside_tolerance'
            else:
                status = ('raw_present_without_canonical' if minute in raw
                          else 'missing_raw_and_canonical')
            counts[status] += 1
            details.append({'minute_utc': minute, 'poll_received_utc': [t for t, _ in readings],
                            'estimate': value, 'error': error, 'status': status})
        summary[name] = {**counts, 'eligible_minutes': len(estimates),
                         'insufficient_poll_minutes': (end - start) // 60 - len(estimates),
                         'mean_absolute_error': sum(errors) / len(errors) if errors else None,
                         'max_absolute_error': max(errors, default=None), 'minutes': details}
    scored = {name: {row['minute_utc']: abs(row['error']) for row in result['minutes']
                     if row['error'] is not None} for name, result in summary.items()}
    for name, errors in scored.items():
        summary[name]['simulated_outages'] = outage_replay(canonical, errors, tolerance)
    shared = sorted(set.intersection(*(set(errors) for errors in scored.values())))
    return {'mode': 'hypothetical_reception_time_estimate', 'rules': summary,
            'measured_reference_minutes': sum(v is not None for v in canonical.values()),
            'changing_reference_minutes': [
                minute for minute, value in sorted(canonical.items())
                if value is not None and canonical.get(minute - 60) is not None
                and abs(value - canonical[minute - 60]) >= tolerance / 2
            ],
            'shared_scored_minutes': len(shared),
            'shared_mean_absolute_error': {
                name: sum(errors[m] for m in shared) / len(shared) if shared else None
                for name, errors in scored.items()}}


def ecowitt_metric(stage, v3, code, profile, start, end, now):
    metric, dbunit, wire_unit, tolerance = profile
    sensor = v3.execute('SELECT id,measurement,unit FROM sensor WHERE station_id=1 AND code=? AND is_active=1',
                        (code,)).fetchone()
    if sensor is None or sensor[1:] != (metric, dbunit):
        raise ValueError(f'Station 1 catalogue metric/unit mismatch: {code}')
    sid = sensor[0]
    polls = [(t, canonical_value(value, unit, wire_unit)) for t, value, unit in stage.execute(
        """SELECT r.received_utc,m.value,m.unit FROM reception r JOIN measurement m ON m.reception_id=r.id
           WHERE r.station_id=1 AND r.message_type='get_livedata_info' AND m.status='valid'
             AND m.metric=? AND m.observed_utc IS NULL AND r.received_utc>=? AND r.received_utc<?
           ORDER BY r.received_utc,r.id""", (metric, start, end))]
    times = [t for t, _ in polls]
    matched, used = [], set()
    counts = Counter(within_tolerance=0, outside_tolerance=0, unmatched_meteobridge=0,
                     invalid_meteobridge=0)
    for collected, value in v3.execute(
        """SELECT collected_at_utc,value FROM hws_direct_raw_sample
           WHERE sensor_id=? AND source_epoch>=? AND source_epoch<?""", (sid, start, end)):
        try:
            dt = datetime.fromisoformat(collected)
            if dt.tzinfo is None or value is None or not math.isfinite(value):
                raise ValueError('Invalid row')
            cycle = dt.timestamp()
        except (TypeError, ValueError, OverflowError):
            counts['invalid_meteobridge'] += 1
            continue
        index = nearest_index(times, cycle)
        if index is None or abs(times[index] - cycle) > 15:
            counts['unmatched_meteobridge'] += 1
            continue
        used.add(index)
        matched.append(abs(times[index] - cycle))
        delta = abs(polls[index][1] - value)
        counts['within_tolerance' if delta <= tolerance else 'outside_tolerance'] += 1

    poll_minutes = {t // 60 * 60 for t in times}
    raw = raw_minutes(v3, sid, start, end)
    canonical = {}
    for minute, value, minimum_time, maximum_time, resolution, source in v3.execute(
        """SELECT o.timestamp_utc,o.value,o.min_timestamp_utc,o.max_timestamp_utc,
                  o.source_resolution_minutes,s.code
           FROM sensor_observation o
           LEFT JOIN import_batch b ON b.id=o.import_batch_id
           LEFT JOIN source_system s ON s.id=b.source_system_id
           WHERE o.sensor_id=? AND o.timestamp_utc>=? AND o.timestamp_utc<?""", (sid, start, end)):
        # Exclude carried values, recovered rows and nulls from the scoring reference.
        measured = (source == LIVE_SOURCE and resolution == 1
                    and value is not None and math.isfinite(value)
                    and minimum_time is not None and maximum_time is not None
                    and minute <= minimum_time <= minute + 59
                    and minute <= maximum_time <= minute + 59)
        canonical[minute] = value if measured else None
    result = {**counts, 'unmatched_direct_polls': len(times) - len(used),
            'valid_unstamped_polls': len(times), 'tolerance': tolerance,
            'median_absolute_collection_offset_seconds': round(median(matched), 3) if matched else None,
            'max_absolute_collection_offset_seconds': round(max(matched), 3) if matched else None,
            'poll_and_meteobridge_raw_minute_overlap': len(poll_minutes.intersection(raw)),
            'poll_minutes_without_meteobridge_raw': len(poll_minutes.difference(raw)),
            'poll_minutes_without_raw_or_canonical_ineligible': len(poll_minutes.difference(raw, canonical))}
    if metric in ECOWITT_REPLAY_METRICS:
        replay = ecowitt_replay(polls, canonical, raw, start, end, tolerance)
        result['poll_estimate_replay'] = replay
        result['backfill_evidence'] = backfill_evidence(v3, sid, code, canonical, raw, replay, start, end, now)
    return result


def build_report(stage_path, v3_path, identity, pilot_start, until, now):
    if not 0 <= pilot_start < until <= pilot_start + 86400:
        raise ValueError('Expected a bounded window within the 24-hour pilot')
    start = (pilot_start + 59) // 60 * 60
    end = min(until, now - SETTLE_SECONDS) // 60 * 60
    if end <= start:
        raise ValueError('No completed minutes beyond the finalization buffer')
    crosswalk = Crosswalk(identity['hub'], identity['device'], start, end,
                          'Operator confirmed sole Tempest on LAN; prior paired UDP evidence')
    with closing(open_readonly(stage_path)) as stage, closing(open_readonly(v3_path)) as v3:
        for db in (stage, v3):
            db.execute('BEGIN')
        if stage.execute('SELECT application_id,user_version FROM pragma_application_id(),pragma_user_version()').fetchone() != (
                APPLICATION_ID, SCHEMA_VERSION):
            raise ValueError('Expected HWS staging schema')
        if v3.execute('PRAGMA user_version').fetchone() != (3,):
            raise ValueError('Expected authoritative SQLite schema v3')
        packets = {}
        for station, kind, received in stage.execute(
            """SELECT station_id,message_type,received_utc FROM reception
               WHERE station_id IN (1,2) AND received_utc>=? AND received_utc<?
               ORDER BY station_id,message_type,received_utc""", (start, end)):
            packets.setdefault(str(station), {}).setdefault(kind, []).append(received)
        measurements = [dict(station=st, metric=metric, status=status, count=count, unstamped=unstamped)
                        for st, metric, status, count, unstamped in stage.execute(
            """SELECT r.station_id,m.metric,m.status,COUNT(*),SUM(m.observed_utc IS NULL)
               FROM reception r JOIN measurement m ON m.reception_id=r.id
               WHERE r.station_id IN (1,2) AND r.received_utc>=? AND r.received_utc<?
               GROUP BY 1,2,3 ORDER BY 1,2,3""", (start, end))]
        return {
            'start_utc': stamp(start), 'end_utc_exclusive': stamp(end), 'minutes': (end - start) // 60,
            'finalization_buffer_seconds': SETTLE_SECONDS,
            'packets': {st: {kind: cadence(times, start, end) for kind, times in groups.items()}
                        for st, groups in packets.items()},
            'measurements': measurements,
            'tempest': tempest_summary(v3_path, Staging(stage_path), crosswalk, start, end, now),
            'ecowitt': {code: ecowitt_metric(stage, v3, code, profile, start, end, now)
                        for code, profile in ECOWITT.items()},
            'limitations': [
                'Canonical rows are checked at report time, not reconstructed at the selection cutoff.',
                'No raw row is not proof of a device outage; verify raw retention and late arrivals.',
                'Ecowitt compares collection times within 15 seconds, allowing reuse of a poll; '
                'its receipt-time minute overlap and replay estimates are diagnostic only. '
                'Repeated poll values do not establish fresh sensor readings.',
                'Outage replay uses overlapping windows of consecutive measured reference minutes; '
                'simulations hide Meteobridge data, not GW3000 polls, and are not independent trials.',
                'The backfill ledger records the latest sensor-hour outcome, not which minutes were '
                'returned or rejected. Zero inserts for a non-core sensor can also mean no query was made.',
            ],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--staging', type=Path, required=True)
    parser.add_argument('--v3', type=Path, required=True)
    parser.add_argument('--identity', type=Path, required=True, help='private capture JSON with hub and device')
    parser.add_argument('--pilot-start', type=int, required=True, help='Unix UTC seconds')
    parser.add_argument('--until', type=int, help='Unix UTC seconds, defaults to pilot start plus 24 hours')
    args = parser.parse_args(argv)
    try:
        until = args.until if args.until is not None else args.pilot_start + 86400
        report = build_report(args.staging, args.v3, json.loads(args.identity.read_text()),
                              args.pilot_start, until, int(time.time()))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f'Pilot report failed: {exc}\n')
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
