#!/usr/bin/env python3

import base64
import datetime as dt
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path("/etc/weathercam/dashboard.env")

EXPRESSIONS = [
    ("daily",          "rain0!0total-sum@D0=mm"),
    ("sum1",           "rain0!0total-sum1=mm"),
    ("rain_rate",      "rain0!0rate-act=mmh"),
    ("total_lasttime", "rain0!0total-lasttime=utc"),
    ("rate_lasttime",  "rain0!0rate-lasttime=utc"),
]

def load_env(path):
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        env[key] = value.strip().strip('"').strip("'")
    return env

def endpoint(raw):
    raw = raw.strip()
    if not raw.lower().startswith(("http://", "https://")):
        raw = "http://" + raw

    u = urllib.parse.urlsplit(raw)

    if not u.hostname:
        raise ValueError("Invalid Meteobridge hostname")

    return urllib.parse.urlunsplit(
        (u.scheme, u.netloc, "/cgi-bin/template.cgi", "", "")
    )

def main():
    env = load_env(ENV_FILE)

    base = endpoint(env["HWS_METEOBRIDGE_URL"])

    template = ";".join(
        f"x{i}=[{expr}]"
        for i, (_, expr) in enumerate(EXPRESSIONS)
    )

    url = base + "?template=" + urllib.parse.quote(template, safe="")

    headers = {"User-Agent": "HWS-Rain-15s-Diagnostic/1"}

    password = env.get("HWS_METEOBRIDGE_PASSWORD", "")
    if password:
        user = env.get("HWS_METEOBRIDGE_USER", "meteobridge")
        token = base64.b64encode(
            f"{user}:{password}".encode()
        ).decode()
        headers["Authorization"] = "Basic " + token

    request = urllib.request.Request(url, headers=headers)

    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read(65536).decode("utf-8", "replace")

    values = {}

    for part in raw.replace("\n", ";").split(";"):
        key, sep, value = part.partition("=")
        if sep:
            values[key.strip()] = value.strip()

    now = dt.datetime.now(dt.timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    result = {name: values.get(f"x{i}", "?")
              for i, (name, _) in enumerate(EXPRESSIONS)}

    print(
        f"{now} UTC  "
        f"daily={result['daily']:>5}  "
        f"sum1={result['sum1']:>5}  "
        f"rate={result['rain_rate']:>5}  "
        f"total_last={result['total_lasttime']}  "
        f"rate_last={result['rate_lasttime']}"
    )

if __name__ == "__main__":
    main()
    
