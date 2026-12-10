# Installed HWS systemd units (no environment contents)

## meteobridge-direct-v3.service
```ini
# /etc/systemd/system/meteobridge-direct-v3.service
[Unit]
Description=Harpenden Meteobridge direct SQLite v3 collector
Wants=network-online.target
After=network-online.target
# Deliberately no Conflicts= or Requires= against the existing weather-station service.

[Service]
Type=simple
User=mgs
Group=mgs
WorkingDirectory=/mnt/weathercam/weather
EnvironmentFile=/etc/weathercam/dashboard.env
ExecStartPre=/usr/bin/test -f /mnt/weathercam/weather/weather_collector.py
ExecStartPre=/usr/bin/test -f /mnt/weathercam/data/harpenden_weather.db
ExecStart=/usr/bin/python3 -u /mnt/weathercam/weather/weather_collector.py --env-file /mnt/weathercam/weather/systemd-empty.env --all-sensors --commit --interval 60 --db /mnt/weathercam/data/harpenden_weather.db
Restart=on-failure
RestartSec=30
TimeoutStopSec=75
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=5
UMask=0077
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

## weathercam.service
```ini
# /etc/systemd/system/weathercam.service
[Unit]
Description=Harpenden Weather Camera V50
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=mgs
WorkingDirectory=/mnt/weathercam/app/current
EnvironmentFile=-/etc/weathercam/dashboard.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /mnt/weathercam/app/current/weather_camera.py
Restart=always
RestartSec=10
KillSignal=SIGTERM

[Install]
WantedBy=multi-user.target
```

## sqlite-weather-publisher.service
```ini
# /etc/systemd/system/sqlite-weather-publisher.service
[Unit]
Description=Harpenden SQLite weather JSON publisher
After=meteobridge-direct-v3.service
Requires=meteobridge-direct-v3.service

[Service]
Type=oneshot
User=mgs
Group=mgs
WorkingDirectory=/mnt/weathercam/weather
ExecStart=/usr/bin/python3 /mnt/weathercam/weather/dashboard.py --db /mnt/weathercam/data/harpenden_weather.db --out-dir /mnt/weathercam/logs
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=5
UMask=0077
```

## sqlite-weather-publisher.timer
```ini
# /etc/systemd/system/sqlite-weather-publisher.timer
[Unit]
Description=Publish Harpenden SQLite weather JSON every minute

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
Persistent=true
Unit=sqlite-weather-publisher.service

[Install]
WantedBy=timers.target
```

## weathercam-dashboard.service
```ini
# /etc/systemd/system/weathercam-dashboard.service
[Unit]
Description=Harpenden Weather Camera dashboard publisher
After=network-online.target weathercam.service
[Service]
Type=oneshot
User=mgs
EnvironmentFile=-/etc/weathercam/dashboard.env
ExecStart=/usr/bin/python3 /mnt/weathercam/app/current/weathercam_dashboard/dashboard.py --upload
```

## weathercam-dashboard.timer
```ini
# /etc/systemd/system/weathercam-dashboard.timer
[Unit]
Description=Publish Harpenden Weather Camera dashboard every 5 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
Persistent=true
Unit=weathercam-dashboard.service
[Install]
WantedBy=timers.target
```

## weathercam-daily-summary.service
```ini
# /etc/systemd/system/weathercam-daily-summary.service
[Unit]
Description=Harpenden Weather Station nightly SQLite summary finaliser
After=local-fs.target

[Service]
Type=oneshot
User=mgs
WorkingDirectory=/mnt/weathercam/weather

ExecStart=/usr/bin/python3 /mnt/weathercam/weather/finalise_daily_summary.py

Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=6

NoNewPrivileges=true
PrivateTmp=true

TimeoutStartSec=15min
```

## weathercam-daily-summary.timer
```ini
# /etc/systemd/system/weathercam-daily-summary.timer
[Unit]
Description=Run Harpenden Weather Station daily summary finaliser

[Timer]
OnCalendar=*-*-* 00:10:00 UTC
Persistent=true
AccuracySec=1min
Unit=weathercam-daily-summary.service

[Install]
WantedBy=timers.target
```

## weathercam-weather-qc.service
```ini
# /etc/systemd/system/weathercam-weather-qc.service
[Unit]
Description=Harpenden Weather Station SQLite quality check
After=local-fs.target weathercam-daily-summary.service

[Service]
Type=oneshot
User=mgs
WorkingDirectory=/mnt/weathercam/weather

ExecStart=/usr/bin/python3 /mnt/weathercam/weather/weather_qc.py --status-file /mnt/weathercam/logs/weather_qc_status.json

Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=6

NoNewPrivileges=true
PrivateTmp=true

TimeoutStartSec=15min
```

## weathercam-weather-qc.timer
```ini
# /etc/systemd/system/weathercam-weather-qc.timer
[Unit]
Description=Run Harpenden Weather Station SQLite quality check

[Timer]
OnCalendar=*-*-* 00:20:00 UTC
Persistent=true
AccuracySec=1min
Unit=weathercam-weather-qc.service

[Install]
WantedBy=timers.target
```

## weathercam-backup.service
```ini
# /etc/systemd/system/weathercam-backup.service
[Unit]
Description=Back up Harpenden Weather Camera data
[Service]
Type=oneshot
EnvironmentFile=-/etc/weathercam/dashboard.env
ExecStart=/bin/bash /mnt/weathercam/app/current/backup.sh
```

## weathercam-backup.timer
```ini
# /etc/systemd/system/weathercam-backup.timer
[Unit]
Description=Back up Harpenden Weather Camera data every night
[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true
Unit=weathercam-backup.service
[Install]
WantedBy=timers.target
```

## hws-sqlite-backup.service
```ini
# /etc/systemd/system/hws-sqlite-backup.service
[Unit]
Description=HWS consistent SQLite v3 backup
After=local-fs.target

[Service]
Type=oneshot
User=mgs
Group=mgs
EnvironmentFile=-/etc/weathercam/sqlite-backup.env
ExecStart=/bin/bash /mnt/weathercam/HWS-Webcam-Control/ops/hws-sqlite-backup.sh
Nice=15
IOSchedulingClass=best-effort
IOSchedulingPriority=7
TimeoutStartSec=2h
NoNewPrivileges=true
PrivateTmp=true
```

## hws-sqlite-backup.timer
```ini
# /etc/systemd/system/hws-sqlite-backup.timer
[Unit]
Description=Daily HWS SQLite v3 backup at 03:00 UTC

[Timer]
OnCalendar=*-*-* 03:00:00 UTC
Persistent=true
AccuracySec=1min
Unit=hws-sqlite-backup.service

[Install]
WantedBy=timers.target
```

## weathercam-alerts.timer
```ini
# /etc/systemd/system/weathercam-alerts.timer
[Unit]
Description=Check Harpenden Weather Camera health every 5 minutes
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
Persistent=true
Unit=weathercam-alerts.service
[Install]
WantedBy=timers.target
```

## weathercam-update.timer
```ini
# /etc/systemd/system/weathercam-update.timer
[Unit]
Description=Check for a new Harpenden Weather Camera release every night
[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=10min
Persistent=true
Unit=weathercam-update.service
[Install]
WantedBy=timers.target
```

## weathercam-digest.timer
```ini
# /etc/systemd/system/weathercam-digest.timer
[Unit]
Description=Send the Harpenden Weather Station weekly digest on Mondays
[Timer]
OnCalendar=Mon *-*-* 08:00:00
Persistent=true
Unit=weathercam-digest.service
[Install]
WantedBy=timers.target
```
