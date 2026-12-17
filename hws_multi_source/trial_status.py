"""Publish a small, public-safe summary of the three-source shadow trial."""

import argparse
import json
import os
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .davis_acceptance import audit
from .meteostick_status import receiver_status
from .pilot_report import ECOWITT_REPLAY_METRICS, ECOWITT, ecowitt_metric, open_readonly, tempest_summary
from .shadow import PROFILES, Crosswalk
from .staging import Staging
from .staging_capacity import snapshot as capacity_snapshot

DAY = 86400
START = int(datetime(2026, 12, 18, tzinfo=timezone.utc).timestamp())
END = START + 7 * DAY
FIELDS = {code: profile for code, profile in ECOWITT.items() if profile[0] in ECOWITT_REPLAY_METRICS}


def outlook(replays, complete):
    results = []
    for code, (metric, *_rest) in FIELDS.items():
        days = [report[code] for report in replays]
        rules = [day['rules']['spread_poll_median'] for day in days]
        reference = sum(day['measured_reference_minutes'] for day in days)
        scored = sum(rule['scored'] for rule in rules)
        within = sum(rule['within_tolerance'] for rule in rules)
        coverage = scored / reference if reference else None
        agreement = within / scored if scored else None
        below = coverage is not None and (coverage < .95 or (agreement is not None and agreement < .99))
        if complete:
            status = ('Numerical screen passed' if not below and scored
                      and all(day['measured_reference_minutes'] for day in days)
                      else 'Numerical screen not met')
        elif below:
            status = 'At risk at current rates'
        elif reference >= 60 and agreement is not None:
            status = 'On track at current rates'
        else:
            status = 'Not enough evidence'
        results.append({'metric': metric, 'reference_minutes': reference, 'scored': scored,
                        'coverage': coverage, 'agreement': agreement, 'outlook': status,
                        'potential_gap_minutes': sum(rule['missing_raw_and_canonical'] for rule in rules)})
    return results


DAVIS_PROBES = {'t3temp': 'Ground temperature', 'th10temp': 'Soil temperature',
                'th10hum': 'Soil moisture', 'th11temp': 'Greenhouse air temperature'}
DAVIS_MAIN = {'th0temp': 'ISS air temperature', 'th0hum': 'ISS humidity',
              'sol0rad': 'ISS solar radiation', 'uv0index': 'ISS UV index'}

SOURCES = ('Davis', 'Ecowitt', 'Tempest')
EVENT_METRICS = {'rain_start_event', 'lightning_event_distance', 'lightning_event_energy',
                 'lightning_average_distance', 'lightning_last_distance'}


def inventory(db, now, tempest_identity):
    rows = db.execute('''SELECT r.station_id,m.sensor_key,m.metric,m.unit,
            max(r.received_utc),max(CASE WHEN m.value IS NOT NULL AND m.status!='invalid'
                                       THEN r.received_utc END)
        FROM measurement m JOIN reception r ON r.id=m.reception_id
        GROUP BY 1,2,3,4 ORDER BY 1,2,3,4''').fetchall()
    channels = []
    seen = set()
    for station, sensor, metric, unit, last, last_usable in rows:
        if station == 2:
            if sensor not in tempest_identity:
                continue
            label = 'Hub' if sensor == tempest_identity[0] else 'Weather sensor'
        elif station == 0 and sensor.startswith('davis:'):
            label = sensor.removeprefix('davis:').replace('tx', 'TX ').replace(':probe', ' / probe ')
        elif station == 0 and sensor == 'receiver:barometer':
            label = 'MeteoStick receiver'
        elif station == 1 and sensor in ('gateway:indoor-main', 'gateway:outdoor-main',
                                          'gateway:lightning', 'gateway:piezo-rain'):
            label = sensor.removeprefix('gateway:').replace('-', ' ').capitalize()
        else:
            continue
        seen.add((station, metric))
        age = max(0, now - last)
        if metric in EVENT_METRICS:
            state, detail = 'unknown', 'Event-driven; silence is not a fault'
        elif last_usable is None or now - last_usable > 900:
            state, detail = 'bad', 'No non-rejected reading in the last 15 minutes'
        else:
            state, detail = 'unknown', 'Received; this is not an accuracy check'
        if station == 0 and sensor.startswith('davis:'):
            if state == 'unknown':
                state = 'warn'
            detail += '; computed RF unverified'
        channels.append({'source': SOURCES[station], 'input': label, 'metric': metric,
                         'unit': unit, 'age_seconds': age, 'state': state, 'detail': detail})
    for metric, unit in (('rain_start_event', 'count'), ('lightning_event_distance', 'km'),
                         ('lightning_event_energy', 'device_raw'), ('lightning_average_distance', 'km')):
        if (2, metric) not in seen:
            channels.append({'source': 'Tempest', 'input': 'Weather sensor', 'metric': metric,
                             'unit': unit, 'age_seconds': None, 'state': 'unknown',
                             'detail': 'No event recorded; silence is not a fault'})
    return channels


def sensor_status(fields, comparison, collectors):
    sensors = []

    def add(source, name, state, detail):
        age = collectors[source]
        if age is None or age > 120:
            state, detail = 'bad', 'Source not reporting to staging recently'
        sensors.append({'source': source, 'sensor': name, 'state': state, 'detail': detail})

    for field in fields:
        message = field['outlook']
        state = ('good' if message in ('On track at current rates', 'Numerical screen passed')
                 else 'bad' if message == 'Numerical screen not met' else 'warn')
        add('Ecowitt', field['metric'].replace('_', ' ').capitalize(), state, message)
    if not comparison:
        return sensors
    for code, row in comparison['tempest_and_ecowitt']['tempest'].items():
        matched, within = row['coverage']['both_sources'], row['both_within_tolerance']
        event_evidence = code not in ('sol2!0rad', 'uv2!0index')
        add('Tempest', PROFILES[code][0].replace('_', ' ').capitalize(),
            'good' if matched and matched == within and event_evidence else 'warn',
            f'{within}/{matched} field-minutes within tolerance' +
            ('' if event_evidence else '; nonzero evidence not assessed here'))
    windows = comparison['davis_probes']
    for code, name in DAVIS_PROBES.items():
        rows = [window['expected_series'][code] for window in windows]
        paired = sum(row['paired'] for row in rows)
        delta = max((row['max_absolute_delta'] for row in rows if row['max_absolute_delta'] is not None),
                    default=None)
        detail = f'{paired} matches; max difference {delta:.2f} {rows[0]["unit"]}' if paired else 'No paired readings'
        add('Davis', name, 'warn', detail + '; CRC pending')
    latest = comparison.get('davis_main', {})
    for code, name in DAVIS_MAIN.items():
        paired = latest.get('tx1', {}).get(code, {}).get('paired', 0)
        add('Davis', name, 'warn', f'{paired} matches; CRC pending' if paired else 'No recent comparison; CRC pending')
    wind = latest.get('tx2', {})
    for metric, name in (('speed_mps', 'Wind speed'), ('non_calm_direction_degrees', 'Wind direction')):
        paired = wind.get(metric, {}).get('paired', 0)
        add('Davis', name, 'warn', f'{paired} matches; CRC pending' if paired else 'No recent comparison; CRC pending')
    add('Davis', 'ISS rainfall', 'warn', 'Event-based comparison; CRC pending')
    return sensors


def summarize(stage, v3, directory, now, tempest_identity):
    reports = []
    missing = 0
    for day in range(7):
        begin = START + day * DAY
        if now < begin + DAY + 600:
            break
        name = datetime.fromtimestamp(begin, timezone.utc).date().isoformat()
        path = directory / f'{name}.json'
        if path.is_file():
            reports.append(json.loads(path.read_text()))
        else:
            missing += 1
    cutoff = min(END, (now - 600) // 60 * 60)
    partial_start = START + max(0, (now - START) // DAY) * DAY
    replays = [report['ecowitt_daily_trial']['fields'] for report in reports]
    with closing(open_readonly(stage)) as staged, closing(open_readonly(v3)) as reference:
        rows = staged.execute('SELECT station_id,max(received_utc) FROM reception GROUP BY station_id').fetchall()
        channels = inventory(staged, now, tempest_identity)
        meteostick = receiver_status(staged, now)
        if cutoff > partial_start and not missing:
            replays.append({code: ecowitt_metric(staged, reference, code, profile, partial_start, cutoff, now)
                            ['poll_estimate_replay'] for code, profile in FIELDS.items()})
    last = dict(rows)
    collectors = {name: max(0, now - last[station]) if station in last else None
                  for station, name in enumerate(SOURCES)}
    complete = len(reports) == 7
    latest = reports[-1] if reports else None
    baseline = directory / 'baseline.json'
    comparison = latest if latest else json.loads(baseline.read_text()) if baseline.is_file() else None
    basis = 'Latest complete day' if latest else 'Pre-trial baseline'
    if START < cutoff < END:
        recent_start = max(START, cutoff - 3600)
        crosswalk = Crosswalk(*tempest_identity, recent_start, cutoff, 'Paired trial Tempest')
        comparison = {
            'tempest_and_ecowitt': {'tempest': tempest_summary(
                v3, Staging(stage), crosswalk, recent_start, cutoff, now)},
            'davis_probes': [audit(stage, v3, 'davis-meteostick', recent_start, cutoff)],
            'davis_main': comparison.get('davis_main', {}) if comparison else {},
        }
        basis = 'Recent settled data (up to 1 hour UTC)'
    tempest = davis = None
    issues = []
    issues.extend(capacity_snapshot(stage, [(report['end_utc'], report['staging_bytes'])
                                            for report in reports])['issues'])
    if missing:
        issues.append(f'{missing} expected daily report(s) missing; outlook is incomplete.')
    for name, age in collectors.items():
        if age is None or age > 120:
            issues.append(f'{name}: no recent staging reception.')
    if comparison:
        tempest_fields = comparison['tempest_and_ecowitt']['tempest'].values()
        tempest = {'matched_field_minutes': sum(row['coverage']['both_sources'] for row in tempest_fields),
                   'within_tolerance': sum(row['both_within_tolerance'] for row in tempest_fields)}
        probes = [row for window in comparison['davis_probes'] for row in window['expected_series'].values()]
        davis = {'probe_matches': sum(row['paired'] for row in probes),
                 'main_matches': sum(row['paired'] for row in comparison.get('davis_main', {})
                                     .get('tx1', {}).values())}
        if any(window['unexpected_probe_fields'] for window in comparison['davis_probes']):
            issues.append('Davis: unused probe fields remain unmapped.')
        if any(window['missing_channels'] for window in comparison['davis_probes']):
            issues.append('Davis: an expected probe was absent in at least one comparison window.')
        if tempest['within_tolerance'] < tempest['matched_field_minutes']:
            issues.append('Tempest: some matched field-minutes exceeded tolerance.')
    fields = outlook(replays, complete)
    for field in fields:
        if field['outlook'] in ('At risk at current rates', 'Numerical screen not met'):
            issues.append('Ecowitt: ' + field['metric'].replace('_', ' ') + ' is below a trial threshold.')
    issues.append('Davis computed-mode RF integrity is not verified by this trial.')
    return {'generated_utc': now, 'days': len(reports), 'target_days': 7,
            'phase': ('Complete' if complete else 'Awaiting final reports' if now >= END else
                      'In progress' if now >= START else 'Baseline only; scoring starts 18 December UTC'),
            'collectors': collectors, 'fields': fields, 'issues': issues,
            'comparison_basis': basis,
            'tempest': tempest, 'davis': davis,
            'sensors': sensor_status(fields, comparison, collectors), 'channels': channels,
            'meteostick': meteostick}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('staging', 'v3', 'reports', 'output'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    parser.add_argument('--tempest-hub', required=True)
    parser.add_argument('--tempest-device', required=True)
    args = parser.parse_args(argv)
    payload = summarize(args.staging, args.v3, args.reports, int(time.time()),
                        (args.tempest_hub, args.tempest_device))
    with tempfile.NamedTemporaryFile(mode='w', dir=args.output.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(payload, out, allow_nan=False)
            out.close()
            os.replace(temporary, args.output)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
