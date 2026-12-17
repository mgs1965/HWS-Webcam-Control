"""Compare selected observations with SQLite v3 without writing either database."""

import argparse
import json
import math
import re
import sqlite3
import sys
import time
import tomllib
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from meteobridge.tools.weather_collector_v3_3 import aggregate

from .selection import Candidate, Policy, Target, select_minute
from .staging import Staging, StagingError

PROFILES = {
    'th2!0temp': ('air_temperature', 'degC', 'degC', 0.5),
    'th2!0hum': ('relative_humidity', 'percent', '%', 3.0),
    'thb2!0press': ('station_pressure', 'hPa', 'mbar', 1.0),
    'sol2!0rad': ('solar_radiation', 'W/m2', 'W/m2', 30.0),
    'uv2!0index': ('uv_index', 'index', 'index', 1.0),
}
LIVE_SOURCE = 'METEOBRIDGE_LIVE'
MAX_MINUTES = 120


class ShadowError(ValueError):
    """The input cannot be compared safely under the pilot contract."""


@dataclass(frozen=True)
class Crosswalk:
    hub: str
    device: str
    valid_from_utc: int
    valid_to_utc: int
    evidence: str

    def __post_init__(self):
        if (not isinstance(self.hub, str) or not re.fullmatch(r'HB-[0-9]+', self.hub)
                or not isinstance(self.device, str) or not re.fullmatch(r'ST-[0-9]+', self.device)):
            raise ShadowError('Crosswalk requires exact Tempest hub and device serials')
        if (type(self.valid_from_utc) is not int or type(self.valid_to_utc) is not int
                or not 0 <= self.valid_from_utc < self.valid_to_utc
                or not isinstance(self.evidence, str) or not self.evidence.strip()):
            raise ShadowError('Crosswalk requires a bounded UTC interval and evidence')


@dataclass(frozen=True)
class Rule:
    code: str
    physical_sensor: str
    policy: Policy
    direct: Crosswalk | None = None

    def __post_init__(self):
        if (not isinstance(self.code, str) or self.code not in PROFILES
                or not isinstance(self.physical_sensor, str) or not self.physical_sensor.strip()):
            raise ShadowError(f'Unsupported pilot sensor or missing identity: {self.code}')
        if (set(self.policy.source_order) != {'meteobridge', 'tempest'}
                or self.policy.circular_degrees
                or self.policy.disagreement_source != 'meteobridge'):
            raise ShadowError('Pilot policy requires these two sources and Meteobridge on disagreement')


@dataclass(frozen=True)
class Sample:
    observed: int
    received: int
    value: float
    flags: int
    reference: str


def load_rules(path: Path) -> list[Rule]:
    with path.open('rb') as config:
        rows = tomllib.load(config).get('sensor')
    if not isinstance(rows, list) or not rows:
        raise ShadowError('Configure at least one [[sensor]] rule')
    rules = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - {
            'code', 'physical_sensor', 'prefer_direct', 'max_age_seconds', 'disagreement_threshold', 'direct',
        }:
            raise ShadowError('Invalid or unknown [[sensor]] rule fields')
        code = row.get('code')
        if not isinstance(code, str) or code not in PROFILES:
            raise ShadowError(f'Unsupported pilot sensor: {code}')
        preferred = row.get('prefer_direct', False)
        if type(preferred) is not bool:
            raise ShadowError('prefer_direct must be true or false')
        order = ('tempest', 'meteobridge') if preferred else ('meteobridge', 'tempest')
        rules.append(Rule(
            code, row['physical_sensor'],
            Policy(order, row.get('max_age_seconds', 180),
                   row.get('disagreement_threshold', PROFILES[code][3])),
            Crosswalk(**row['direct']) if 'direct' in row else None,
        ))
    if len({rule.code for rule in rules}) != len(rules):
        raise ShadowError('Each canonical sensor may have only one pilot rule')
    return rules


def _read_v3(path: Path, rule: Rule, start: int, end: int):
    with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        if db.execute('PRAGMA user_version').fetchone()[0] != 3:
            raise ShadowError('Expected authoritative SQLite schema v3')
        if not db.execute('SELECT 1 FROM source_system WHERE code=?', (LIVE_SOURCE,)).fetchone():
            raise ShadowError('Authoritative DB has no Meteobridge live source')
        sensor = db.execute(
            'SELECT id, measurement, unit FROM sensor WHERE station_id=2 AND code=? AND is_active=1',
            (rule.code,),
        ).fetchone()
        if sensor is None or tuple(sensor)[1:] != PROFILES[rule.code][:2]:
            raise ShadowError(f'Canonical sensor, metric or unit mismatch: {rule.code}')
        sid = sensor['id']
        raw = db.execute(
            """SELECT source_epoch, value, quality_flags, collected_at_utc, finalized
               FROM hws_direct_raw_sample WHERE sensor_id=? AND source_epoch>=? AND source_epoch<?
               ORDER BY source_epoch""", (sid, start, end),
        ).fetchall()
        existing = db.execute(
            """SELECT o.timestamp_utc, o.value, o.quality_flags, o.source_resolution_minutes,
                      o.import_batch_id, s.code AS source
               FROM sensor_observation o
               LEFT JOIN import_batch b ON o.import_batch_id=b.id
               LEFT JOIN source_system s ON b.source_system_id=s.id
               WHERE o.sensor_id=? AND o.timestamp_utc>=? AND o.timestamp_utc<?
               ORDER BY o.timestamp_utc""", (sid, start, end),
        ).fetchall()
        return sid, raw, {row['timestamp_utc']: dict(row) for row in existing}


def _collect_meteobridge(rows, sid, as_of):
    samples = defaultdict(list)
    rejected = Counter()
    for row in rows:
        observed = row['source_epoch']
        minute = observed // 60 * 60
        try:
            stamp = datetime.fromisoformat(row['collected_at_utc'])
            if stamp.tzinfo is None:
                raise ValueError('UTC offset is required')
            logged_time = stamp.timestamp()
            received = math.ceil(logged_time)
        except (ValueError, TypeError, OverflowError):
            rejected['invalid_meteobridge_collection_time'] += 1
            continue
        if logged_time < observed:
            rejected['meteobridge_cycle_started_before_observation'] += 1
        elif received > as_of(minute):
            rejected['late_meteobridge_sample'] += 1
        elif not math.isfinite(row['value']):
            rejected['invalid_meteobridge_value'] += 1
        else:
            samples[minute].append(Sample(observed, received, row['value'], row['quality_flags'],
                                          f'v3:raw:{sid}:{observed}'))
    return samples, rejected


def _collect_tempest(staging, rule, start, end, as_of):
    samples = defaultdict(dict)
    conflicts = set()
    rejected = Counter()
    mapping = rule.direct
    if staging is None:
        return {}, rejected, 'not_supplied'
    if mapping is None:
        return {}, rejected, 'no_verified_crosswalk'
    metric, _, wire_unit, _ = PROFILES[rule.code]
    try:
        rows = staging.observations(2, mapping.hub, mapping.device, metric, start, end)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_CANTOPEN):
            raise
        return {}, rejected, f'unavailable:{exc.sqlite_errorname}'
    except StagingError as exc:
        raise ShadowError(f'Staging schema rejected: {exc}') from exc
    for row in rows:
        observed, received = row['observed_utc'], row['received_utc']
        minute = observed // 60 * 60
        if not mapping.valid_from_utc <= minute or minute + 60 > mapping.valid_to_utc:
            rejected['outside_crosswalk'] += 1
        elif row['status'] != 'valid' or row['value'] is None or not math.isfinite(row['value']):
            rejected['invalid_tempest_sample'] += 1
        elif (row['message_type'] != 'obs_st' or row['kind'] != 'raw'
              or row['interval_seconds'] is not None or row['unit'] != wire_unit):
            rejected['incompatible_tempest_semantics_or_unit'] += 1
        elif not observed <= received <= as_of(minute):
            rejected['tempest_sample_outside_cutoff'] += 1
        else:
            sample = Sample(observed, received, row['value'], 0,
                            f"staging:{row['reception_id']}:{row['ordinal']}")
            prior = samples[minute].get(observed)
            if prior is not None:
                if sample.value != prior.value:
                    conflicts.add(minute)
                    continue
                rejected['duplicate_tempest_sample'] += 1
            if prior is None or (received, sample.reference) < (prior.received, prior.reference):
                samples[minute][observed] = sample
    for minute in conflicts:
        del samples[minute]
        rejected['conflicting_tempest_minute'] += 1
    return {minute: list(rows.values()) for minute, rows in samples.items()}, rejected, 'read'


def _candidate(target, code, minute, source, samples):
    value, minimum, maximum, min_ts, max_ts, flags = aggregate(
        code, [(s.observed, s.value, s.flags) for s in samples]
    )
    candidate = Candidate(target, source, f'{code}:{minute}', minute, 60,
                          max(s.observed for s in samples), max(s.received for s in samples), value)
    details = {
        'sample_refs': sorted(s.reference for s in samples),
        'min_value': minimum, 'max_value': maximum,
        'min_timestamp_utc': min_ts, 'max_timestamp_utc': max_ts,
        # The existing live flag describes Meteobridge; do not assign it to Tempest.
        'quality_flags': flags if source == 'meteobridge' else None,
        'availability_delay_seconds': candidate.received_utc - candidate.observed_utc,
        'availability_basis': 'v3_poll_cycle_start' if source == 'meteobridge' else 'udp_reception',
    }
    return candidate, details


def compare_window(v3: Path, staging: Staging | None, rule: Rule, start: int,
                   end: int, now: int, lag_seconds: int = 60) -> dict:
    if (start < 0 or start % 60 or end % 60 or not 0 < end - start <= MAX_MINUTES * 60
            or not 0 <= lag_seconds <= 600 or end + lag_seconds > now):
        raise ShadowError('Use a completed, UTC minute-aligned window of at most 120 minutes')

    def cutoff(minute):
        return minute + 60 + lag_seconds

    sid, raw, existing = _read_v3(v3, rule, start, end)
    meteo, discarded = _collect_meteobridge(raw, sid, cutoff)
    raw_minutes = {}
    for sample in raw:
        minute = sample['source_epoch'] // 60 * 60
        raw_minutes[minute] = raw_minutes.get(minute, False) or not sample['finalized']
    direct, rejected, direct_status = _collect_tempest(staging, rule, start, end, cutoff)
    metric, unit, _, _ = PROFILES[rule.code]
    target = Target(2, rule.physical_sensor, metric, unit, 'sample_minute_mean')
    coverage = Counter({key: 0 for key in (
        'meteobridge', 'tempest', 'both_sources', 'disagreements', 'canonical_existing',
        'selected', 'selected_meteobridge', 'selected_tempest',
        'existing_preserved', 'would_fill', 'unfilled',
    )})
    minutes = []
    for minute in range(start, end, 60):
        candidates, details = [], {}
        for source, buckets in (('meteobridge', meteo), ('tempest', direct)):
            if samples := buckets.get(minute):
                candidate, provenance = _candidate(target, rule.code, minute, source, samples)
                eligibility = select_minute(target, minute, cutoff(minute), [candidate], rule.policy)
                details[source] = {**asdict(candidate), **provenance, 'eligible': eligibility.selected is not None}
                if eligibility.selected:
                    coverage[source] += 1
                candidates.append(candidate)
        decision = select_minute(target, minute, cutoff(minute), candidates, rule.policy)
        stored = existing.get(minute)
        selected = decision.selected.source if decision.selected else None
        coverage['both_sources'] += sum(entry['eligible'] for entry in details.values()) == 2
        coverage['disagreements'] += bool(decision.disagreements)
        coverage['canonical_existing'] += stored is not None
        coverage['selected'] += selected is not None
        if selected:
            coverage[f'selected_{selected}'] += 1
        stored_value = stored['value'] if stored is not None else None
        candidate_deltas = {}
        if stored_value is not None and stored['source_resolution_minutes'] == 1:
            candidate_deltas = {
                source: entry['value'] - stored_value
                for source, entry in details.items() if entry['eligible']
            }
        status = 'existing_preserved' if stored is not None else 'would_fill' if selected else 'unfilled'
        coverage[status] += 1
        minutes.append({
            'minute_utc': minute, 'cutoff_utc': cutoff(minute), 'candidates': details,
            'selected': selected, 'canonical_status': status, 'canonical': stored,
            'meteobridge_raw_present': minute in raw_minutes,
            'meteobridge_raw_pending': raw_minutes.get(minute, False),
            'candidate_minus_canonical': candidate_deltas,
            'selected_minus_canonical': candidate_deltas.get(selected),
            'disagreements': [
                {'sources': [d.first.source, d.second.source], 'difference': d.difference}
                for d in decision.disagreements
            ],
        })
    return {
        'code': rule.code, 'sensor_id': sid, 'tempest_status': direct_status,
        'crosswalk': asdict(rule.direct) if rule.direct else None,
        'policy': asdict(rule.policy), 'coverage': dict(coverage),
        'excluded_samples': dict(discarded + rejected), 'minutes': minutes,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v3', type=Path, required=True)
    parser.add_argument('--staging', type=Path)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--start-utc', type=int, required=True)
    parser.add_argument('--end-utc', type=int, required=True)
    parser.add_argument('--lag-seconds', type=int, default=60)
    args = parser.parse_args(argv)
    try:
        rules = load_rules(args.config)
        staging = Staging(args.staging) if args.staging else None
        now = int(time.time())
        reports = [
            compare_window(args.v3, staging, rule, args.start_utc, args.end_utc, now, args.lag_seconds)
            for rule in rules
        ]
        print(json.dumps({'mode': 'read_only_shadow', 'sensors': reports}, allow_nan=False, sort_keys=True))
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        print(f'Shadow comparison failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
