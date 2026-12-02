#!/usr/bin/env python3
"""Read-only, one-request Meteobridge minute-rain diagnostic.

Uses same template.cgi request format as working weather_station.py.
No retries, database writes, configuration changes, or background polling.
"""
import argparse
import base64
import os
from pathlib import Path
import sys
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

FIELDS = (
    ('davis_minute', 'rain0total-sum1=mm'),
    ('davis_hour', 'rain0total-sum60=mm'),
    ('davis_today', 'rain0total-sumday=mm'),
    ('tempest_minute', 'rain2!0total-sum1=mm'),
    ('tempest_hour', 'rain2!0total-sum60=mm'),
    ('tempest_today', 'rain2!0total-sumday=mm'),
)

def read_env(path):
    if not path.is_file():
        raise ValueError('Environment file not found')
    result = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        result[key.removeprefix('export ').strip()] = value.strip().strip('"').strip("'")
    return {**result, **os.environ}

def endpoint(raw):
    if not raw:
        raise ValueError('HWS_METEOBRIDGE_URL missing')
    raw = raw.strip()
    if not raw.lower().startswith(('http://', 'https://')):
        raw = 'http://' + raw
    parsed = urlsplit(raw)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Invalid Meteobridge URL')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('URL must not contain credentials, query or fragment')
    if parsed.path not in ('', '/', '/cgi-bin/template.cgi'):
        raise ValueError('Unexpected Meteobridge URL path')
    return urlunsplit((parsed.scheme, parsed.netloc, '/cgi-bin/template.cgi', '', ''))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=Path('/etc/weathercam/dashboard.env'))
    parser.add_argument('--timeout', type=float, default=20)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 30:
        parser.error('timeout must be 1..30 seconds')
    env = read_env(args.env_file)
    base = endpoint(env.get('HWS_METEOBRIDGE_URL'))
    template = ';'.join(f'{key}=[{expr}]' for key, expr in FIELDS)
    url = base + '?template=' + quote(template, safe='')
    headers = {'User-Agent': 'HWS-Webcam-Control weather_station/1'}
    password = env.get('HWS_METEOBRIDGE_PASSWORD', '')
    if password:
        user = env.get('HWS_METEOBRIDGE_USER', 'meteobridge')
        headers['Authorization'] = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()
    print('One read-only Meteobridge request; no retries, no SQLite writes')
    print('Expressions:', len(FIELDS))
    try:
        with urlopen(Request(url, headers=headers), timeout=args.timeout) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('Response exceeded 64 KiB')
            text = raw.decode('utf-8', errors='replace')
            print('HTTP status:', response.status)
    except HTTPError as exc:
        print('HTTP error:', exc.code, file=sys.stderr)
        return 2
    except (URLError, TimeoutError, OSError) as exc:
        print('Request failed:', type(exc).__name__, str(exc), file=sys.stderr)
        return 2
    values = {}
    for part in text.replace('\n', ';').split(';'):
        key, separator, value = part.partition('=')
        if separator:
            values[key.strip()] = value.strip()
    print('\nRainfall readings (mm):')
    for key, expr in FIELDS:
        value = values.get(key, 'UNAVAILABLE')
        unresolved = value in ('', '--', 'UNAVAILABLE') or value.startswith('[')
        status = 'UNRESOLVED' if unresolved else 'RETURNED'
        print(f'{key:18} {value:>16}  {status}  [{expr}]')
    print('\nA zero minute total during dry weather confirms syntax only, not accumulation semantics.')
    return 0

if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        print('Configuration error:', exc, file=sys.stderr)
        sys.exit(2)
