#!/usr/bin/env python3

import base64
import os
import urllib.parse
import urllib.request

host = os.environ["HWS_METEOBRIDGE_URL"].strip()

if not host.startswith(("http://", "https://")):
    host = "http://" + host

url = host.rstrip("/") + "/cgi-bin/meteobridge"

user = os.environ.get("HWS_METEOBRIDGE_USER", "meteobridge")
password = os.environ["HWS_METEOBRIDGE_PASSWORD"]

token = base64.b64encode(
    f"{user}:{password}".encode()
).decode()

form = {
    "page": "7",
    "subpage": "2",
    "debug": "0",
    "session": "",
    "stype": "",
    "xhistsensor": "th0temp",
    "xhistyear": "2026",
    "xhistmonth": "12",
    "xhistday": "1",
    "xhisthour": "14",
    "setdate": "set date",
}

request = urllib.request.Request(
    url,
    data=urllib.parse.urlencode(form).encode(),
    headers={
        "Authorization": "Basic " + token,
        "User-Agent": "HWS-PRO2-minute-recovery/1",
        "Content-Type": "application/x-www-form-urlencoded",
    },
    method="POST",
)

with urllib.request.urlopen(request, timeout=30) as response:
    data = response.read(2 * 1024 * 1024)

path = "/tmp/meteobridge-th0temp-20261201-14.html"

with open(path, "wb") as output:
    output.write(data)

print("bytes:", len(data))
print("saved:", path)
