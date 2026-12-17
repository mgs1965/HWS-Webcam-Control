"""Read staging size, daily trial growth and free space; never delete data."""

import argparse
import json
import shutil
from pathlib import Path

MIB = 1024**2
GIB = 1024**3


def assess(points, current, free):
    growth = [(b[1] - a[1]) * 86400 / (b[0] - a[0])
              for a, b in zip(points, points[1:]) if b[0] > a[0]]
    latest = growth[-1] if growth else None
    issues = []
    if latest is not None and latest >= 100 * MIB:
        issues.append('Staging database growth reached 100 MiB/day')
    if free < 20 * GIB:
        issues.append('Staging filesystem has less than 20 GiB free')
    return {'status': 'warning' if issues else 'ok' if growth else 'baseline_only',
            'database_bytes_including_sidecars': current, 'free_bytes': free,
            'latest_growth_bytes_per_day': latest, 'daily_sizes_available': len(points),
            'issues': issues}


def snapshot(staging, points):
    current = staging.stat().st_size
    for suffix in ('-wal', '-shm'):
        try:
            current += Path(str(staging) + suffix).stat().st_size
        except FileNotFoundError:
            pass
    return assess(points, current, shutil.disk_usage(staging).free)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('staging', type=Path)
    parser.add_argument('reports', type=Path)
    args = parser.parse_args(argv)
    points = []
    for path in sorted(args.reports.glob('2026-12-??.json')):
        report = json.loads(path.read_text())
        points.append((report['end_utc'], report['staging_bytes']))
    print(json.dumps(snapshot(args.staging, points), indent=2))


if __name__ == '__main__':
    main()
