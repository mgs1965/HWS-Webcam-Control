"""Rehearse direct-source minute ingestion in a memory-only SQLite v3 clone."""

import json
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median

from meteobridge.tools.weather_collector_v3_3 import aggregate, insert_live_minute

from .ecowitt import canonical_value
from .fallback_policy import review_estimate
from .meteobridge_history import ECOWITT_BOUNDS, HISTORY_BOUNDS, HistoryCheck, check_minute
from .pilot_report import ECOWITT, ECOWITT_REPLAY_METRICS, open_readonly, poll_times_cover_minute
from .shadow import LIVE_SOURCE, PROFILES
from .staging import APPLICATION_ID, SCHEMA_VERSION

SOURCE_CODE = 'TEMPEST_LIVE'
ESTIMATE_SOURCE = 'ECOWITT_POLL_ESTIMATE_FIXTURE'
ARCHIVE_SOURCE = 'ECOWITT_SD_ESTIMATE_FIXTURE'
HISTORY_SOURCE = 'METEOBRIDGE_LIVE_RECOVERY'


@dataclass(frozen=True)
class GapEvidence:
    code: str
    minute: int
    normal_backfill_finished: bool
    history: HistoryCheck

    def permits(self, code, minute):
        return (self.code == code and self.minute == minute
                and self.normal_backfill_finished is True
                and self.history == HistoryCheck('review_gap', 'explicit_missing_value'))


def require_fixture(db):
    if any(name not in ('main', 'temp') or path for _, name, path in db.execute('PRAGMA database_list')):
        raise ValueError('Rehearsal requires a memory-only fixture without attached databases')
    if db.in_transaction or db.execute('PRAGMA user_version').fetchone()[0] != 3:
        raise ValueError('Rehearsal requires a v3 fixture and owns its transaction')
    db.execute('PRAGMA foreign_keys=ON')


def raw_minute(db, sid, minute):
    return db.execute(
        """SELECT source_epoch,value,quality_flags FROM hws_direct_raw_sample
           WHERE sensor_id=? AND source_epoch>=? AND source_epoch<? ORDER BY source_epoch""",
        (sid, minute, minute + 60),
    ).fetchall()


def existing_minute(db, sid, minute):
    return db.execute('SELECT 1 FROM sensor_observation WHERE timestamp_utc=? AND sensor_id=?',
                      (minute, sid)).fetchone() is not None


def rehearse_tempest(db: sqlite3.Connection, report: dict, capture_id: str, *, evidence) -> int:
    """Rehearse Tempest fills only after exact history and backfill checks."""
    require_fixture(db)
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', capture_id):
        raise ValueError('A stable capture ID is required for provenance')
    code = report['code']
    if code not in PROFILES:
        raise ValueError('Not a supported Tempest pilot series')
    metric, unit, _, _ = PROFILES[code]
    sid = report['sensor_id']
    inserted = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        sensor = db.execute(
            'SELECT station_id,code,measurement,unit,is_active FROM sensor WHERE id=?', (sid,)
        ).fetchone()
        if sensor is None or tuple(sensor) != (2, code, metric, unit, 1):
            raise ValueError('Shadow and fixture sensor catalogues differ')
        for minute in report['minutes']:
            if minute['selected'] != 'tempest' or minute['canonical_status'] != 'would_fill':
                continue
            start = minute['minute_utc']
            proof = evidence.get(start)
            if (proof is None or not proof.permits(code, start) or minute['meteobridge_raw_present']
                    or existing_minute(db, sid, start) or raw_minute(db, sid, start)):
                continue
            candidate = minute['candidates']['tempest']
            refs = candidate['sample_refs']
            value = candidate['value']
            target = candidate['target']
            if (not candidate['eligible'] or candidate['interval_start_utc'] != start
                    or candidate['interval_seconds'] != 60 or start < 0 or start % 60
                    or candidate['source'] != 'tempest' or not report['crosswalk'] or not refs
                    or (target['station_id'], target['metric'], target['unit'], target['aggregation'])
                    != (2, metric, unit, 'sample_minute_mean')
                    or type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError('Tempest candidate missing interval, eligibility or provenance')
            batch = fixture_batch(db, SOURCE_CODE, f'staging:tempest:{capture_id}', len(refs), 1, 0, {
                'code': code, 'minute_utc': start, 'event_id': candidate['event_id'],
                'method': 'tempest_gap_fill',
                'hub': report['crosswalk']['hub'], 'device': report['crosswalk']['device'],
                'observed_utc': candidate['observed_utc'], 'received_utc': candidate['received_utc'],
                'decision_cutoff_utc': minute['cutoff_utc'],
                'sample_refs': refs,
            })
            if not insert_live_minute(
                db, start, sid, value, candidate['min_value'], candidate['max_value'],
                candidate['min_timestamp_utc'], candidate['max_timestamp_utc'], batch, 0,
            ):
                raise sqlite3.IntegrityError('Canonical insert did not consume the provenance batch')
            inserted += 1
    return inserted


def fixture_sensor(db, code, minute):
    if type(minute) is not int or minute < 0 or minute % 60 or code not in HISTORY_BOUNDS:
        raise ValueError('Expected a supported fallback series and UTC minute')
    station, profiles = (2, PROFILES) if code in PROFILES else (1, ECOWITT)
    metric, unit, _, _ = profiles[code]
    sensor = db.execute(
        'SELECT id,measurement,unit FROM sensor WHERE station_id=? AND code=? AND is_active=1',
        (station, code),
    ).fetchone()
    if sensor is None or tuple(sensor)[1:] != (metric, unit):
        raise ValueError('Fixture fallback sensor catalogue mismatch')
    return sensor[0]


def fixture_batch(db, source, path, read, inserted, updated, details):
    db.execute('INSERT INTO source_system(code) VALUES (?) ON CONFLICT(code) DO NOTHING', (source,))
    source_id = db.execute('SELECT id FROM source_system WHERE code=?', (source,)).fetchone()[0]
    now = datetime.now(timezone.utc).isoformat()
    return db.execute(
        """INSERT INTO import_batch(source_system_id,source_path,started_at,completed_at,
               rows_read,rows_inserted,rows_updated,status,message)
           VALUES (?,?,?,?,?,?,?,'completed',?)""",
        (source_id, path, now, now, read, inserted, updated, json.dumps(details, sort_keys=True)),
    ).lastrowid


def rehearse_ecowitt_estimate(db, code, minute, polls, capture_id):
    """Try an already-approved hypothetical estimate, not a backfill eligibility decision."""
    return _rehearse_ecowitt_poll(db, code, minute, polls, capture_id)


def rehearse_staged_ecowitt(db, staging, receiver_id, code, minute, capture_id, *,
                            evidence: GapEvidence, independently_fresh=None):
    """Rehearse a poll median from a verified staging receiver, not an arbitrary value."""
    require_fixture(db)
    if code not in ECOWITT_BOUNDS or type(minute) is not int or minute < 0 or minute % 60:
        raise ValueError('Expected a supported Ecowitt series and aligned UTC minute')
    if not receiver_id:
        raise ValueError('A verified Ecowitt receiver ID is required')
    if not evidence.permits(code, minute):
        return False
    metric, _, wire_unit, _ = ECOWITT[code]
    slot = 'gateway:indoor-main' if metric == 'station_pressure' else 'gateway:outdoor-main'
    low, high = ECOWITT_BOUNDS[code]
    by_second = {}
    with closing(open_readonly(staging)) as stage:
        if stage.execute('SELECT application_id,user_version FROM pragma_application_id(),pragma_user_version()'
                         ).fetchone() != (APPLICATION_ID, SCHEMA_VERSION):
            raise ValueError('Expected HWS staging schema')
        rows = stage.execute(
            """SELECT r.received_utc,m.value,m.unit,r.id,m.ordinal
               FROM reception r JOIN measurement m ON m.reception_id=r.id
               WHERE r.station_id=1 AND r.receiver_id=? AND r.message_type='get_livedata_info'
                 AND m.sensor_key=? AND m.metric=? AND m.status='valid' AND m.observed_utc IS NULL
                 AND r.received_utc>=? AND r.received_utc<?
               ORDER BY r.received_utc,r.id,m.ordinal""",
            (receiver_id, slot, metric, minute, minute + 60),
        )
        for second, value, unit, reception, ordinal in rows:
            value = canonical_value(value, unit, wire_unit)
            if not low <= value <= high:
                raise ValueError('Staged Ecowitt value outside the canonical sensor range')
            by_second.setdefault(second, {}).setdefault(value, []).append(f'staging:{reception}:{ordinal}')
    polls = []
    refs = []
    for second, values in by_second.items():
        if len(values) == 1:
            value, sample_refs = next(iter(values.items()))
            polls.append((second, value))
            refs.extend(sample_refs)
    return _rehearse_ecowitt_poll(db, code, minute, polls, capture_id,
                                  staged=(receiver_id, refs, independently_fresh, evidence))


def _rehearse_ecowitt_poll(db, code, minute, polls, capture_id, *, staged=None):
    require_fixture(db)
    if code not in ECOWITT or ECOWITT[code][0] not in ECOWITT_REPLAY_METRICS:
        raise ValueError('Expected a supported Ecowitt poll estimate series')
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', capture_id):
        raise ValueError('A stable capture ID is required for provenance')
    polls = tuple(polls)
    if staged is not None and not poll_times_cover_minute(minute, [t for t, _ in polls]):
        return False
    if (any(type(t) is not int or type(v) not in (int, float) or not math.isfinite(v) for t, v in polls)
            or not poll_times_cover_minute(minute, [t for t, _ in polls])):
        raise ValueError('Estimate requires valid polls spread across the minute')
    with db:
        db.execute('BEGIN IMMEDIATE')
        sid = fixture_sensor(db, code, minute)
        low, high = ECOWITT_BOUNDS[code]
        if any(not low <= v <= high for _, v in polls):
            raise ValueError('Poll value outside the fixture sensor range')
        exists = existing_minute(db, sid, minute)
        provenance = {}
        if staged is not None:
            receiver, refs, fresh, evidence = staged
            if review_estimate(minute, [t for t, _ in polls], enabled=True,
                               existing_row=exists, pending_raw=bool(raw_minute(db, sid, minute)),
                               backfill_eligible=evidence.normal_backfill_finished,
                               sensor_hour_queried=evidence.normal_backfill_finished, history=evidence.history,
                               independently_fresh=fresh, verified_staging=True) != 'review_only':
                return False
            provenance = {'receiver_id': receiver, 'sample_refs': refs, 'independent_freshness': fresh}
        elif exists:
            return False
        batch = fixture_batch(db, ESTIMATE_SOURCE, f'staging:ecowitt:{capture_id}', len(polls), 1, 0, {
            'code': code, 'minute_utc': minute, 'method': 'spread_poll_median',
            'time_basis': 'gateway_poll_reception', 'polls': polls, **provenance,
        })
        if not insert_live_minute(db, minute, sid, median(v for _, v in polls),
                                  None, None, None, None, batch, 0):
            raise sqlite3.IntegrityError('Estimate provenance batch was not consumed')
        return True


def rehearse_ecowitt_archive(db, code, minute, archive_utc, value, archive_ref, *,
                            evidence: GapEvidence, independently_fresh: bool):
    """Rehearse a gateway snapshot as an estimate; archive time is not sensor time."""
    require_fixture(db)
    if code not in ECOWITT_BOUNDS:
        raise ValueError('Expected an approved Ecowitt archive estimate series')
    low, high = ECOWITT_BOUNDS[code]
    if (type(archive_utc) is not int or archive_utc // 60 * 60 != minute
            or type(value) not in (int, float) or not low <= value <= high
            or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', archive_ref)):
        raise ValueError('Archive estimate requires a valid same-minute snapshot and reference')
    with db:
        db.execute('BEGIN IMMEDIATE')
        sid = fixture_sensor(db, code, minute)
        if (not evidence.permits(code, minute) or independently_fresh is not True
                or existing_minute(db, sid, minute) or raw_minute(db, sid, minute)):
            return False
        batch = fixture_batch(db, ARCHIVE_SOURCE, f'archive:ecowitt:{archive_ref}', 1, 1, 0, {
            'code': code, 'minute_utc': minute, 'archive_utc': archive_utc,
            'method': 'sd_snapshot_estimate', 'time_basis': 'gateway_archive_snapshot',
        })
        if not insert_live_minute(db, minute, sid, value, None, None, None, None, batch, 0):
            raise sqlite3.IntegrityError('Archive estimate provenance batch was not consumed')
        return True


def rehearse_meteobridge_correction(db, code, minute, *, fetch_history=None):
    """Replace only a marked same-station fallback using live raw or exact history."""
    require_fixture(db)
    with db:
        db.execute('BEGIN IMMEDIATE')
        sid = fixture_sensor(db, code, minute)
        fallback = db.execute(
            """SELECT o.import_batch_id,o.value,s.code,b.source_path,b.message FROM sensor_observation o
               JOIN import_batch b ON b.id=o.import_batch_id
               JOIN source_system s ON s.id=b.source_system_id
               WHERE o.timestamp_utc=? AND o.sensor_id=?""", (minute, sid),
        ).fetchone()
        if fallback is None:
            return False
        original_batch, original_value, source, path, details = fallback
        markers = ({SOURCE_CODE: ('staging:tempest:', 'tempest_gap_fill')} if code in PROFILES else {
            ESTIMATE_SOURCE: ('staging:ecowitt:', 'spread_poll_median'),
            ARCHIVE_SOURCE: ('archive:ecowitt:', 'sd_snapshot_estimate'),
        })
        if source not in markers or not path or not path.startswith(markers[source][0]) or not details:
            return False
        metadata = json.loads(details)
        if not isinstance(metadata, dict) or (
                metadata.get('code'), metadata.get('minute_utc'), metadata.get('method'),
        ) != (code, minute, markers[source][1]):
            return False
        raw = raw_minute(db, sid, minute)
        audit = {
            'code': code, 'minute_utc': minute, 'superseded_batch_id': original_batch,
            'superseded_value': original_value,
        }
        if raw:
            low, high = HISTORY_BOUNDS[code]
            if any(not isinstance(v, (int, float)) or not low <= v <= high for _, v, _ in raw):
                raise ValueError('Invalid Meteobridge raw value; fallback was preserved')
            value, minimum, maximum, low_time, high_time, flags = aggregate(code, raw)
            source, path, count = LIVE_SOURCE, 'fixture:meteobridge:correction', len(raw)
            audit['source_epochs'] = [r[0] for r in raw]
        elif fetch_history is not None:
            history = check_minute(code, minute, fetch_history)
            if history.decision != 'defer_to_backfill':
                return False
            value, minimum, maximum = history.value, history.min_value, history.max_value
            low_time = high_time = None
            flags = 0
            source, path, count = HISTORY_SOURCE, 'fixture:meteobridge:history-correction', 1
            audit['time_basis'] = 'meteobridge_history_minute'
        else:
            return False
        batch = fixture_batch(db, source, path, count, 0, 1, audit)
        updated = db.execute(
            """UPDATE sensor_observation SET value=?, min_value=?, max_value=?, min_timestamp_utc=?,
                   max_timestamp_utc=?, import_batch_id=?, quality_flags=?
               WHERE timestamp_utc=? AND sensor_id=? AND import_batch_id=?""",
            (value, minimum, maximum, low_time, high_time, batch, flags, minute, sid, original_batch),
        ).rowcount
        if updated != 1:
            raise sqlite3.IntegrityError('Correction did not replace exactly one fallback')
        return True
