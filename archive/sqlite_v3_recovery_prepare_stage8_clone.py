#!/usr/bin/env python3
"""Stage 8 rehearsal-clone preparation utility.

Creates a NEW isolated directory containing a consistent weather snapshot
(SQLite online backup API, source opened read-only) and a fully initialised
checkpoint database with the single approved checkpoint and RUNNING attempt.
The attempt's starting batch is captured dynamically from the clone.

Never contacts Meteobridge and never writes to the source database.
"""

import argparse
import os
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import sqlite_v3_recovery_attempts as attempts
import sqlite_v3_recovery_checkpoints as checkpoints
import sqlite_v3_recovery_retry as retry
from sqlite_v3_recovery_production_snapshot import capture
from sqlite_v3_recovery_stage7_execution_coordinator import PRODUCTION_WEATHER
from sqlite_v3_recovery_stage8_config import (
    ANALYSIS_ROOT,
    APPROVED_HOUR,
    APPROVED_SENSOR,
    PRESERVED_BASES,
    RehearsalConfig,
    _safe_path,
)

STATION = 0
MISSING_TS = APPROVED_HOUR + 24 * 60  # 03:24 UTC
SNAPSHOT_SQL = Path(__file__).resolve().with_name(
    "sqlite_v3_recovery_production_snapshot.sql"
)


def _readonly(path):
    return sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True)


def _source_identity(path):
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise RuntimeError("Symbolic-link source prohibited")
    if any(
        part.startswith((
            "hws-stage8-production-clone-20261207",
            "hws-stage8-production-clone-20261208",
        ))
        for part in path.parts
    ):
        raise RuntimeError("Preserved or interrupted Stage 8 source prohibited")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RuntimeError("Source must be a regular, non-hard-linked database")
    for base in PRESERVED_BASES:
        for name in ("weather.db", "checkpoints.db"):
            protected = base / name
            if protected.exists() and path.samefile(protected):
                raise RuntimeError("Preserved Stage 8 source identity prohibited")
    return info.st_dev, info.st_ino


def _require_source_identity(path, expected):
    if _source_identity(path) != expected:
        raise RuntimeError("Source device/inode identity changed")


class _CreatedFiles:
    """Keep descriptors open so removed files cannot reuse recorded inodes."""

    def __init__(self, base):
        self.base = base
        self.files = {}
        self.directory = None
        base.mkdir(mode=0o700)
        try:
            self.directory = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except BaseException:
            # Do not remove a directory whose identity could not be pinned.
            raise RuntimeError(f"Cannot pin new directory; evidence retained at {base}")

    def _validate_directory(self):
        _safe_path(self.base)
        current = self.base.lstat()
        pinned = os.fstat(self.directory)
        if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise RuntimeError("Preparation directory identity changed")

    def reserve(self, name):
        self._validate_directory()
        fd = os.open(
            name, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
            0o600, dir_fd=self.directory,
        )
        self.files[name] = fd

    def _inventory(self):
        self._validate_directory()
        found = {}
        for name in os.listdir(self.directory):
            if name not in self.files:
                raise RuntimeError(f"Unowned preparation entry: {name}")
            info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            pinned = os.fstat(self.files[name])
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != (pinned.st_dev, pinned.st_ino)
            ):
                raise RuntimeError(f"Preparation file identity changed: {name}")
            found[name] = info
        return found

    def remove_sidecars(self):
        inventory = self._inventory()
        if any(
            info.st_size
            for name, info in inventory.items()
            if name.endswith(("-wal", "-shm", "-journal"))
        ):
            raise RuntimeError("Nonempty SQLite sidecar after preparation")
        for name in inventory:
            if name.endswith(("-wal", "-shm", "-journal")):
                os.unlink(name, dir_fd=self.directory)

    def cleanup(self):
        # Validate the entire inventory before removing anything. SQLite may
        # recreate sidecars; an unpinned replacement must be kept as evidence.
        for name in self._inventory():
            os.unlink(name, dir_fd=self.directory)
        self._validate_directory()
        self.base.rmdir()

    def close(self):
        for fd in self.files.values():
            os.close(fd)
        if self.directory is not None:
            os.close(self.directory)


def _check_missing(weather_path):
    with closing(_readonly(weather_path)) as db:
        row = db.execute(
            "SELECT id FROM sensor WHERE station_id=? AND code=?",
            (STATION, APPROVED_SENSOR),
        ).fetchone()
        if row is None:
            raise RuntimeError("Approved sensor missing from snapshot")
        observed = {
            ts for (ts,) in db.execute(
                """SELECT timestamp_utc FROM sensor_observation
                   WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?
                     AND source_resolution_minutes=1""",
                (row[0], APPROVED_HOUR, APPROVED_HOUR + 3600),
            )
            if ts % 60 == 0
        }
    missing = sorted(set(range(APPROVED_HOUR, APPROVED_HOUR + 3600, 60)) - observed)
    if missing != [MISSING_TS]:
        raise RuntimeError(
            "Snapshot must have exactly one missing observation at 03:24 UTC"
        )


def _backup(source, destination, expected_identity):
    _require_source_identity(source, expected_identity)
    src = _readonly(source)
    try:
        _require_source_identity(source, expected_identity)
        dst = sqlite3.connect(f"{destination.as_uri()}?mode=rw", uri=True)
        try:
            _require_source_identity(source, expected_identity)
            src.backup(dst)
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("Cannot normalise snapshot journal mode")
        finally:
            dst.close()
    finally:
        src.close()
        _require_source_identity(source, expected_identity)


def _build_checkpoints(path):
    db = checkpoints.connect(str(path))
    try:
        checkpoints.initialise(db)
        attempts.initialise(db)
        retry.migrate(db)
        db.executescript(SNAPSHOT_SQL.read_text())
        checkpoints.register(db, STATION, APPROVED_SENSOR, APPROVED_HOUR, 1)
    finally:
        db.close()


def prepare(
    source_weather, base, *, allowed_parent=ANALYSIS_ROOT, fixture_only=False,
):
    """Prepare a new clone; fixture_only is an API-only disposable-test override."""
    source = Path(source_weather)
    if not source.is_absolute() or ".." in source.parts:
        raise RuntimeError("Explicit absolute source path required")
    source_identity = _source_identity(source)
    base = _safe_path(base)
    if fixture_only:
        parent = _safe_path(allowed_parent)
        info = parent.lstat()
        if (
            not parent.is_relative_to(Path(tempfile.gettempdir()).resolve())
            or not parent.name.startswith("hws-stage8-tests-")
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or source.parent != parent
        ):
            raise RuntimeError("Fixture override requires an isolated private test directory")
    elif source != PRODUCTION_WEATHER or Path(allowed_parent) != ANALYSIS_ROOT:
        raise RuntimeError("Exact approved production source and analysis root required")
    if base.parent != Path(allowed_parent):
        raise RuntimeError("Rehearsal directory must be a direct child of the approved root")
    if base.exists() or base.is_symlink():
        raise RuntimeError("Rehearsal directory must not already exist")

    created = _CreatedFiles(base)
    weather, cps = base / "weather.db", base / "checkpoints.db"
    source_fd = None
    try:
        source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
        pinned = os.fstat(source_fd)
        if (pinned.st_dev, pinned.st_ino) != source_identity:
            raise RuntimeError("Source device/inode identity changed")
        for path in (weather, cps):
            for suffix in ("", "-wal", "-shm", "-journal"):
                created.reserve(path.name + suffix)
        _backup(source, weather, source_identity)
        created._inventory()
        _check_missing(weather)
        created._inventory()
        _build_checkpoints(cps)
        created._inventory()
        result = capture(weather, cps, 1, STATION, APPROVED_SENSOR, APPROVED_HOUR, 1)
        if result["attempt_id"] != 1 or result["missing"] != [MISSING_TS]:
            raise RuntimeError("Unexpected registered attempt")
        created.remove_sidecars()
        RehearsalConfig(base, str(uuid4())).validate()
    except BaseException as error:
        try:
            created.cleanup()
        except (OSError, RuntimeError) as cleanup_error:
            raise RuntimeError(
                f"Preparation failed ({error}); cleanup unsafe or incomplete "
                f"({cleanup_error}); evidence retained at {base}"
            ) from error
        raise
    finally:
        if source_fd is not None:
            os.close(source_fd)
        created.close()
    return {
        "base": str(base),
        "weather": str(weather),
        "checkpoints": str(cps),
        "starting_batch": result["starting_batch"],
        "missing": result["missing"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-weather", required=True)
    parser.add_argument("--base", required=True, help="New directory to create")
    args = parser.parse_args(argv)
    info = prepare(args.source_weather, args.base)
    for key, value in info.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
