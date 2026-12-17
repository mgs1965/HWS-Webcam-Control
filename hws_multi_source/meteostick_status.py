"""Summarize live MeteoStick receiver and per-transmitter RF reception."""

from statistics import mean

ROLES = ('ISS', 'Wind', 'Ground temperature', 'Soil and greenhouse')
WINDOWS = (3600, 86400)


def signal_stats(samples, start):
    rows = [(ts, value) for ts, value in samples if ts >= start]
    if not rows:
        return {'records': 0, 'mean_dbm': None, 'min_dbm': None, 'max_dbm': None,
                'max_gap_seconds': None, 'gaps_at_least_minute': 0}
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    values = [value for _, value in rows]
    return {'records': len(rows), 'mean_dbm': round(mean(values), 1),
            'min_dbm': min(values), 'max_dbm': max(values),
            'max_gap_seconds': max(gaps, default=None),
            'gaps_at_least_minute': sum(gap >= 60 for gap in gaps)}


def receiver_status(db, now):
    transmitters = {n: [] for n in range(1, 5)}
    diagnostics = {}
    rows = db.execute('''SELECT r.received_utc, m.sensor_key, m.metric, m.value
        FROM reception r JOIN measurement m ON m.reception_id=r.id
        WHERE r.station_id=0 AND r.receiver_id='davis-meteostick'
          AND r.received_utc BETWEEN ? AND ? AND m.value IS NOT NULL AND m.status!='invalid'
          AND (m.metric='radio_signal_strength' OR m.sensor_key='receiver:barometer')
        ORDER BY r.received_utc,r.id''', (now - max(WINDOWS), now))
    for ts, sensor, metric, value in rows:
        if sensor == 'receiver:barometer':
            diagnostics[metric] = {'value': value, 'age_seconds': now - ts}
        elif sensor in ('davis:tx1', 'davis:tx2', 'davis:tx3', 'davis:tx4'):
            transmitters[int(sensor[-1])].append((ts, value))
    summary = []
    for n, role in enumerate(ROLES, 1):
        samples = transmitters[n]
        age = now - samples[-1][0] if samples else None
        periods = {str(seconds): signal_stats(samples, now - seconds) for seconds in WINDOWS}
        recent = periods['3600']
        state = ('bad' if age is None or age >= 120 else
                 'warn' if age >= 60 or recent['gaps_at_least_minute'] else
                 'unknown' if recent['max_gap_seconds'] is None else 'good')
        summary.append({'tx': n, 'role': role, 'state': state, 'age_seconds': age,
                        'last_dbm': samples[-1][1] if samples else None, 'windows': periods})
    last_rf = min((row['age_seconds'] for row in summary if row['age_seconds'] is not None), default=None)
    last_local = min((row['age_seconds'] for row in diagnostics.values()), default=None)
    return {'last_rf_age_seconds': last_rf, 'last_local_age_seconds': last_local,
            'transmitters': summary,
            'diagnostics': {key: diagnostics[key] for key in
                            ('receiver_temperature', 'receiver_pressure', 'rf_diagnostic_percentage',
                             'rf_packets_ok', 'rf_packets_failed') if key in diagnostics}}
