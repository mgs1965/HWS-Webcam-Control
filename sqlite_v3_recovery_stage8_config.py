"""Explicit, pinned identities for a separately approved Stage 8 rehearsal."""

import sqlite3
import stat
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from sqlite_v3_recovery_stage7_execution_coordinator import validate_paths

APPROVED_SENSOR = "th0temp"
APPROVED_HOUR = 1796266800
STARTING_BATCH = 8337
PROTECTED_ROOT = Path("/mnt/weathercam/data")
ANALYSIS_ROOT = Path("/mnt/weathercam/meteobridge-analysis")
PRESERVED_BASES = (
    ANALYSIS_ROOT / "hws-stage8-production-clone-20261207T162932Z",
    ANALYSIS_ROOT / "hws-stage8-production-clone-20261208T084117Z",
)


def _safe_path(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise RuntimeError("Explicit absolute rehearsal path required")
    if path == PROTECTED_ROOT or PROTECTED_ROOT in path.parents:
        raise RuntimeError("Production database prohibited")
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise RuntimeError("Symbolic-link rehearsal path prohibited")
    if any(
        part.startswith((
            "hws-stage8-production-clone-20261207",
            "hws-stage8-production-clone-20261208",
        ))
        for part in path.parts
    ):
        raise RuntimeError("Preserved Stage 8 clone prohibited")
    return path


def _identity(path, directory=False):
    info = path.lstat()
    valid_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not valid_type(info.st_mode):
        raise RuntimeError("Invalid rehearsal file type")
    if info.st_uid != 1000 or info.st_mode & 0o022:
        raise RuntimeError("Invalid rehearsal ownership or permissions")
    if not directory and info.st_nlink != 1:
        raise RuntimeError("Hard-linked rehearsal database prohibited")
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class RehearsalConfig:
    """Caller supplies an approved new path and a unique authorisation ID.

    Constructing this object does not grant service authorisation.
    No database is opened or created by configuration validation.
    """

    base: Path
    authorisation_id: str
    _identities: tuple = field(init=False, repr=False)

    def __post_init__(self):
        if str(UUID(self.authorisation_id)) != self.authorisation_id:
            raise ValueError("Canonical authorisation UUID required")
        base = _safe_path(self.base)
        if base == ANALYSIS_ROOT:
            raise RuntimeError("Dedicated rehearsal directory required")
        object.__setattr__(self, "base", base)
        identities = self._current_identities()
        if identities[1] == identities[2]:
            raise RuntimeError("Database identities must differ")
        object.__setattr__(self, "_identities", identities)

    @property
    def weather(self):
        return self.base / "weather.db"

    @property
    def checkpoints(self):
        return self.base / "checkpoints.db"

    @property
    def lock(self):
        return self.base / "stage8-execution.lock"

    def _current_identities(self):
        identities = (
            _identity(_safe_path(self.base), directory=True),
            _identity(_safe_path(self.weather)),
            _identity(_safe_path(self.checkpoints)),
        )
        # Retain Stage 7's production inode checks, including aliases such as
        # bind mounts that do not increase a SQLite file's hard-link count.
        validate_paths(self.weather, self.checkpoints)
        for candidate in (self.weather, self.checkpoints):
            for base in PRESERVED_BASES:
                for name in ("weather.db", "checkpoints.db"):
                    protected = base / name
                    if protected.exists() and candidate.samefile(protected):
                        raise RuntimeError("Preserved Stage 8 database alias prohibited")
        return identities

    def validate(self):
        if self._current_identities() != self._identities:
            raise RuntimeError("Rehearsal database identity changed")
        return self

    def require_fixture(self):
        root = Path("/tmp")
        if (
            self.base.parent.parent != root
            or not self.base.parent.name.startswith("hws-stage8-tests-")
        ):
            raise RuntimeError("Mock lifecycle requires an isolated disposable fixture")
        return self.validate()

    def connect(self, kind, *, writable=False):
        self.validate()
        if kind not in ("weather", "checkpoints"):
            raise ValueError("Unknown rehearsal database")
        path = getattr(self, kind)
        db = sqlite3.connect(
            f"{path.as_uri()}?mode={'rw' if writable else 'ro'}",
            uri=True,
        )
        try:
            self.validate()
            db.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            db.close()
            raise
        return db


def require_config(config):
    if not isinstance(config, RehearsalConfig):
        raise RuntimeError("Explicit approved rehearsal configuration required")
    return config.validate()
