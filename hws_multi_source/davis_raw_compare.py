"""Compare direct TX1 o3 readings with references from a known capture window."""

import argparse
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

from .davis_raw import decode_iss, parse_frame
from .pilot_report import open_readonly


def compare(capture, reference, start, end):
    observed = defaultdict(list)
    rejected = Counter()
    with capture.open('rb') as stream:
        for line in stream:
            try:
                packet = parse_frame(line)
                reading = decode_iss(*packet) if packet else None
            except ValueError as exc:
                rejected[str(exc)] += 1
                continue
            if reading:
                observed[reading[0]].append(reading[1])
    results = {}
    with closing(open_readonly(reference)) as db:
        for code in ('th0temp', 'th0hum'):
            samples = [v for v, in db.execute('''SELECT r.value
                FROM hws_direct_raw_sample r JOIN sensor s ON s.id=r.sensor_id
                WHERE s.station_id=0 AND s.code=? AND r.quality_flags=0
                  AND r.source_epoch>=? AND r.source_epoch<?''', (code, start, end))]
            raw = observed[code]
            results[code] = {'decoded': len(raw), 'reference_samples': len(samples),
                             'decoded_range': [min(raw), max(raw)] if raw else None,
                             'reference_range': [min(samples), max(samples)] if samples else None,
                             'absolute_median_difference': abs(median(raw) - median(samples))
                             if raw and samples else None}
        rain = observed['rain_tip_counter']
        daily = db.execute('''SELECT day_utc,rain_today_mm FROM weather_daily_observation
            WHERE timestamp_utc>=? AND timestamp_utc<? AND quality_flags=0
              AND rain_today_mm IS NOT NULL ORDER BY timestamp_utc''', (start, end)).fetchall()
    results['rain'] = {
        'decoded_tip_counter_frames': len(rain),
        'decoded_counter_range': [min(rain), max(rain)] if rain else None,
        'reference_daily_counter_samples': len(daily),
        'reference_counter_changed': len(set(daily)) > 1 if len(daily) >= 2 else None,
        'event_agreement_verified': False,
    }
    return {'start_utc': start, 'end_utc': end, 'basis': 'window overlap, not packet-time pairs',
            'results': results, 'rejected': dict(rejected), 'production_eligible': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('start', type=int)
    parser.add_argument('end', type=int)
    args = parser.parse_args(argv)
    if not 0 < args.end - args.start <= 7200:
        parser.error('Provide the bounded capture window in UTC epoch seconds')
    print(json.dumps(compare(args.capture, args.reference, args.start, args.end), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
