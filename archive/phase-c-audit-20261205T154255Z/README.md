# Phase C configuration audit outputs

Generated from Jupiter-1 using read-only SQLite queries and filesystem/systemd inspection. No production data, services, schedules or files are changed.

- `schema.sql`: actual schema DDL (review before publishing)
- `sensors.csv`: full sensor catalogue
- `sources.csv`, `quality_flags.csv`: reference catalogues
- `BASELINE.md`: release, checksums, integrity and retention snapshot
- `systemd-units.md`, `systemd-status.md`: unit definitions and timer states
- `artifact-inventory.md`: potential temporary files, **not a deletion list**
- `retention-review.md`: observational retention status

## Publication safety
Review exports for private paths, secrets, credentials and unexpected tenant details before committing. Unit definitions may contain arguments or Environment= values: redact any credentials before publishing. Do not commit database files, test clones, backup archives, credentials, or environment files.

## Architecture update
Use these exports to update `docs/architecture/SQLITE_V3_ARCHITECTURE.md` with verified schema, sensor mappings, timers and backup behaviour. Do not overwrite it automatically. Record source commit and date. Eight-day expiry remains pending until sufficient elapsed time.
