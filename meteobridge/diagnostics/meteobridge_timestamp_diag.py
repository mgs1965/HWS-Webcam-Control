#!/usr/bin/env python3
"""One-request read-only Meteobridge timestamp selector diagnostic.

Uses the proven semicolon-separated template.cgi GET format. Does not write
files, change configuration, retry, or contact SQLite.
"""
import argparse
import base64
import datetime as dt
import os
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

# Candidate selectors. An unresolved expression is printed literally by some
# Meteobridge versions; the diagnostic does not treat that as a valid timestamp.
FIELDS = (
    ('davis_value', 'th0!0temp-act'),
    ('davis_lasttime', 'th0!0temp-lasttime'),
    ('davis_lasttime_utc', 'th0!0temp-lasttime=utc'),
    ('tempest_value', 'th2!0temp-act'),
    ('tempest_lasttime', 'th2!0temp-lasttime'),
    ('tempest_lasttime_utc', 'th2!0temp-lasttime=utc'),
    ('wittboy_value', 'th1!0temp-act'),
    ('wittboy_lasttime', 'th1!0temp-lasttime'),
)

def read_env(path):
    if not path.is_file():
        raise ValueError('Environment file not found')
    result = {}
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        result[key.removeprefix('export ').strip()] = value.strip().strip('"').strip("'")
    return result

def endpoint(base):
    base = (base or '').strip()
    if not base:
        raise ValueError('HWS_METEOBRIDGE_URL missing')
    if not base.lower().startswith(('http://', 'https://')):
        base = 'http://' + base
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Invalid Meteobridge URL')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('URL must not contain credentials, query or fragment')
    if parsed.path not in ('', '/', '/cgi-bin/template.cgi'):
        raise ValueError('Unexpected Meteobridge URL path')
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, '/cgi-bin/template.cgi', '', ''))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=Path('/etc/weathercam/dashboard.env'))
    parser.add_argument('--timeout', type=float, default=20)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 30:
        parser.error('timeout must be 1..30 seconds')
    env = {**read_env(args.env_file), **os.environ}
    base = endpoint(env.get('HWS_METEOBRIDGE_URL'))
    user = env.get('HWS_METEOBRIDGE_USER', 'meteobridge')
    password = env.get('HWS_METEOBRIDGE_PASSWORD', '')
    template = ';'.join(f'{key}=[{expression}]' for key, expression in FIELDS)
    url = base + '?template=' + urllib.parse.quote(template, safe='')
    headers = {'User-Agent': 'HWS-Webcam-Control weather_station/1'}
    if password:
        token = base64.b64encode(f'{user}:{password}'.encode()).decode()
        headers['Authorization'] = 'Basic ' + token
    started = dt.datetime.now(dt.timezone.utc)
    print('Read-only timestamp diagnostic: one request, no retries, no writes')
    print('Request UTC:', started.isoformat())
    print('Endpoint:', base)
    print('Expressions:', len(FIELDS))
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            data = response.read(65537)
            if len(data) > 65536:
                raise ValueError('Response exceeds 64 KiB')
            text = data.decode('utf-8', errors='replace')
            print('HTTP status:', response.status)
    except urllib.error.HTTPError as error:
        print('HTTP error:', error.code, file=sys.stderr)
        return 2
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        print('Request failed:', type(error).__name__, str(error), file=sys.stderr)
        return 2
    values = {}
    for part in text.replace('\n', ';').split(';'):
        key, separator, value = part.partition('=')
        if separator:
            values[key.strip()] = value.strip()
    print('\nResults:')
    for key, expression in FIELDS:
        value = values.get(key, 'MISSING')
        unresolved = value in ('', '--', 'MISSING') or value.startswith('[')
        label = 'UNRESOLVED' if unresolved else 'RETURNED'
        print(f'{key:24} {value:32} {label}  [{expression}]')
    print('\nReturned timestamp-like values must be verified for format and timezone.')
    print('No source timestamps or canonical observations were written.')
    return 0

if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        print('Configuration error:', error, file=sys.stderr)
        sys.exit(2)
