"""Explicit, pinned identities for a separately approved Stage 8 rehearsal."""

import sqlite3
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import UUID

from sqlite_v3_recovery_stage7_execution_coordinator import validate_paths

APPROVED_SENSOR = "th0temp"
APPROVED_HOUR = 1796266800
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


def reconciliation_code_digest():
    from sqlite_v3_recovery_stage8_authorisation import canonical_digest
    from sqlite_v3_recovery_stage8_deployment import PYTHON_DESTINATION, source_fingerprints

    source = Path(__file__).parent
    fingerprints = source_fingerprints(source, installed=source == PYTHON_DESTINATION)
    if len(fingerprints) != 44:
        raise RuntimeError("Reconciliation requires the reviewed 44-artifact release")
    return canonical_digest(fingerprints)


@dataclass(frozen=True)
class WorkerRun:
    version: int
    run_id: str
    execution_id: str
    base: str
    identities: tuple
    starting_batch: int
    code_digest: str
    engine_digest: str
    worker_boot_id: str
    worker_unit: str
    worker_invocation_id: str
    bus_id: str
    manager_owner: str
    cgroup: str
    cgroup_identity: tuple
    policy_digest: str
    fixture: bool

    def __post_init__(self):
        import re
        from sqlite_v3_recovery_stage8_authorisation import canonical_uuid, digest_value

        if type(self.version) is not int or self.version != 1 or type(self.fixture) is not bool:
            raise ValueError("Unsupported worker binding")
        for key in ("run_id", "execution_id", "worker_boot_id", "worker_invocation_id"):
            canonical_uuid(getattr(self, key))
        for key in ("code_digest", "engine_digest", "policy_digest"):
            digest_value(getattr(self, key))
        if (
            type(self.base) is not str or str(_safe_path(self.base)) != self.base
            or type(self.starting_batch) is not int or self.starting_batch <= 0
            or self.worker_unit != f"hws-stage8-davis-clone@{self.execution_id}.service"
            or type(self.bus_id) is not str or not re.fullmatch("[0-9a-f]{32}", self.bus_id)
            or type(self.manager_owner) is not str
            or not re.fullmatch(r":[0-9]+\.[0-9]+", self.manager_owner)
        ):
            raise ValueError("Invalid worker identity")
        if type(self.cgroup) is not str:
            raise ValueError("Invalid worker cgroup binding")
        path = Path(self.cgroup)
        if (
            not path.is_absolute() or str(path) != self.cgroup
            or ".." in path.parts or path.name != self.worker_unit
        ):
            raise ValueError("Invalid worker cgroup binding")
        if type(self.identities) is not tuple:
            raise ValueError("Invalid worker file identities")
        pairs = (*self.identities, self.cgroup_identity)
        if (
            type(self.identities) is not tuple or len(self.identities) != 3
            or any(type(pair) is not tuple or len(pair) != 2 for pair in pairs)
            or any(type(n) is not int or n <= 0 for pair in pairs for n in pair)
        ):
            raise ValueError("Invalid worker file identities")

    def as_dict(self):
        value = asdict(self)
        value["identities"] = [list(pair) for pair in self.identities]
        value["cgroup_identity"] = list(self.cgroup_identity)
        return value

    @classmethod
    def parse(cls, content):
        from sqlite_v3_recovery_stage8_authorisation import strict_json

        value = strict_json(content)
        if type(value) is not dict or set(value) != set(cls.__dataclass_fields__):
            raise ValueError("Worker binding fields invalid")
        if (
            type(value["identities"]) is not list
            or any(type(pair) is not list for pair in value["identities"])
            or type(value["cgroup_identity"]) is not list
        ):
            raise ValueError("Worker identities invalid")
        value["identities"] = tuple(tuple(pair) for pair in value["identities"])
        value["cgroup_identity"] = tuple(value["cgroup_identity"])
        return cls(**value)
