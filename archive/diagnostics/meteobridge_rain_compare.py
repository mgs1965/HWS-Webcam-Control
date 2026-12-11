#!/usr/bin/env python3

import base64
import os
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path("/etc/weathercam/dashboard.env")

EXPRESSIONS = [
    ("Davis daily alias",       "rain0total-sum@D0=mm"),
    ("Davis daily ch0",         "rain0!0total-sum@D0=mm"),
    ("Davis 1-min alias",       "rain0total-sum1=mm"),
    ("Davis 1-min ch0",         "rain0!0total-sum1=mm"),
    ("Davis rate alias",        "rain0rate-act=mmh"),
    ("Davis rate ch0",          "rain0!0rate-act=mmh"),
]

def load_env(path):
    env = {}
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.removeprefix("export ").strip()
            value = value.strip().strip('"').strip("'")
            env[key] = value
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

    raw_url = env.get("HWS_METEOBRIDGE_URL")
    if not raw_url:
        raise SystemExit("HWS_METEOBRIDGE_URL is not configured")

    base = endpoint(raw_url)

    fields = []
    for i, (_, expression) in enumerate(EXPRESSIONS):
        fields.append(f"x{i}=[{expression}]")

    template = ";".join(fields)

    url = base + "?template=" + urllib.parse.quote(template, safe="")

    headers = {
        "User-Agent": "HWS-Rain-Compare/1"
    }

    password = env.get("HWS_METEOBRIDGE_PASSWORD", "")
    if password:
        user = env.get("HWS_METEOBRIDGE_USER", "meteobridge")
        token = base64.b64encode(
            f"{user}:{password}".encode()
        ).decode()
        headers["Authorization"] = "Basic " + token

    request = urllib.request.Request(url, headers=headers)

    print("Harpenden Meteobridge rainfall comparison")
    print("ONE read-only Meteobridge request")
    print("No SQLite writes")
    print()

    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read(65536).decode("utf-8", "replace")

    values = {}

    for part in raw.replace("\n", ";").split(";"):
        key, sep, value = part.partition("=")
        if sep:
            values[key.strip()] = value.strip()

    print(f"{'Description':25} {'Expression':32} Result")
    print("-" * 78)

    for i, (description, expression) in enumerate(EXPRESSIONS):
        print(
            f"{description:25} "
            f"{expression:32} "
            f"{values.get(f'x{i}', '<missing>')}"
        )

if __name__ == "__main__":
    main()
