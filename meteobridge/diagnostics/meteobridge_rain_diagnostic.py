import os
import sys
from pathlib import Path

sys.path.insert(0, "/mnt/weathercam/app/current")

import weather_station as ws

env = Path("/etc/weathercam/dashboard.env")

for line in env.read_text().splitlines():
    if "=" not in line or line.strip().startswith("#"):
        continue

    key, value = line.split("=", 1)
    os.environ.setdefault(
        key.strip(),
        value.strip().strip('"').strip("'")
    )

fields = [
    ("davis_current", "rain0!0total-act=mm"),
    ("davis_hour", "rain0total-sum60=mm"),
    ("davis_today", "rain0total-sumday=mm"),

    ("tempest_current", "rain2!0total-act=mm"),
    ("tempest_hour", "rain2!0total-sum60=mm"),
    ("tempest_today", "rain2!0total-sumday=mm"),
]

url = ws.meteobridge_url(
    os.environ["HWS_METEOBRIDGE_URL"],
    fields
)

print("Read-only rainfall diagnostic")
print("One Meteobridge request")

response = ws.fetch_text(
    url,
    timeout=20,
    headers={
        "Authorization": ws._meteobridge_headers().get(
            "Authorization", ""
        )
    } if ws._meteobridge_headers() else {}
)

for item in response.split(";"):
    print(item)
