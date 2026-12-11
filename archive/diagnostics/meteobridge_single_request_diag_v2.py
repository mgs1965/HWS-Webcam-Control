#!/usr/bin/env python3
"""One-request read-only Meteobridge diagnostic, matching weather_station.py template syntax."""
import argparse
import base64
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

FIELDS = (
    ('davis_temp', 'th0!0temp-act'),
    ('wittboy_temp', 'th1!0temp-act'),
    ('tempest_temp', 'th2!0temp-act'),
)

def read_env(path):
    result = {}
    if not path.is_file():
        raise ValueError('Environment file not found')
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.removeprefix('export ').strip()
        result[key] = value.strip().strip('"').strip("'")
    return result

def endpoint(base):
    base = (base or '').strip()
    if not base:
        raise ValueError('HWS_METEOBRIDGE_URL missing')
    if not base.lower().startswith(('http://', 'https://')):
        base = 'http://' + base
    parsed = urllib.parse.urlsplit(base)
    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Invalid host or embedded credentials in URL')
    if parsed.scheme not in ('http', 'https'):
        raise ValueError('Only HTTP(S) supported')
    if parsed.query or parsed.fragment:
        raise ValueError('Expected host or template.cgi URL without query/fragment')
    if parsed.path not in ('', '/', '/cgi-bin/template.cgi'):
        raise ValueError('Unexpected URL path')
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, '/cgi-bin/template.cgi', '', ''))

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--env-file', type=Path, default=Path('/etc/weathercam/dashboard.env'))
    p.add_argument('--timeout', type=float, default=20)
    args = p.parse_args()
    if not 1 <= args.timeout <= 30:
        p.error('timeout must be between 1 and 30 seconds')
    env = {**read_env(args.env_file), **os.environ}
    base = endpoint(env.get('HWS_METEOBRIDGE_URL'))
    user = env.get('HWS_METEOBRIDGE_USER', 'meteobridge')
    password = env.get('HWS_METEOBRIDGE_PASSWORD', '')
    template = ';'.join(f'{key}=[{expr}]' for key, expr in FIELDS)
    url = base + '?template=' + urllib.parse.quote(template, safe='')
    headers = {'User-Agent': 'HWS-Webcam-Control weather_station/1'}
    if password:
        headers['Authorization'] = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()
    print('Read-only; one HTTP request, no retries, no SQLite writes')
    print('Start UTC:', datetime.now(timezone.utc).isoformat())
    print('Endpoint:', base)
    print('Probes:', len(FIELDS))
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('Response larger than 64 KiB')
            text = raw.decode('utf-8', errors='replace')
            print('HTTP status:', response.status)
    except urllib.error.HTTPError as exc:
        print('HTTP error:', exc.code, file=sys.stderr)
        return 2
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print('Request failed:', type(exc).__name__, str(exc), file=sys.stderr)
        return 2
    values = {}
    for part in text.replace('\n', ';').split(';'):
        key, sep, value = part.partition('=')
        if sep:
            values[key.strip()] = value.strip()
    print('\nMeteobridge response:')
    for key, expr in FIELDS:
        value = values.get(key, 'UNAVAILABLE')
        print(f'  {key:18} {value:>16} [{expr}]')
    if not any(values.get(key) not in (None, '', '--') for key, _ in FIELDS):
        print('No usable sensor values; verify physical sensor syntax before expanding.')
        return 3
    print('\nDiagnostic only. These values do not establish original observation timestamps.')
    return 0

if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        print('Configuration error:', exc, file=sys.stderr)
        sys.exit(2)
