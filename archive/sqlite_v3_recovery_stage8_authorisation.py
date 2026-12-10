#!/usr/bin/env python3
"""Stage 8 clone-only execution authorisation."""

import argparse
import hashlib
import json
import os
import stat
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

AUTHORISATION = Path(
    "/etc/weathercam/stage8-clone-authorisation.conf"
)

EXPECTED = "HWS_STAGE8_CLONE_RECOVERY_ENABLED=1"
LEDGER_ROOT = Path("/var/lib/hws-recovery/stage8-reconciliation-claims")
RECONCILIATION_GRANTS = Path("/etc/weathercam")


def canonical_digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def canonical_uuid(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError("Canonical UUID required")
    return value


def digest_value(value):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("Canonical SHA-256 required")
    return value


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate reconciliation field")
        result[key] = value
    return result


def strict_json(content):
    return json.loads(content, object_pairs_hook=unique_object)


@dataclass(frozen=True)
class ReconciliationGrant:
    version: int
    purpose: str
    operation_id: str
    execution_id: str
    run_id: str
    base: str
    identities: tuple
    checkpoint_id: int
    attempt_id: int
    starting_batch: int
    worker_boot_id: str
    worker_unit: str
    worker_invocation_id: str
    grant_boot_id: str
    issued_at: int
    expires_at: int
    action: str
    batch_id: int | None
    evidence_digest: str
    code_digest: str
    generation: str
    fence_version: int
    launch_digest: str
    supersedes: str | None

    def __post_init__(self):
        for key in ("version", "checkpoint_id", "attempt_id", "fence_version"):
            if type(getattr(self, key)) is not int or getattr(self, key) != 1:
                raise ValueError("Unsupported reconciliation schema or target")
        for key in ("operation_id", "execution_id", "run_id", "worker_boot_id",
                    "worker_invocation_id", "grant_boot_id", "generation"):
            canonical_uuid(getattr(self, key))
        if self.operation_id in (self.execution_id, self.run_id):
            raise ValueError("A new reconciliation operation UUID is required")
        if self.supersedes is not None:
            canonical_uuid(self.supersedes)
            if self.supersedes == self.operation_id:
                raise ValueError("Reconciliation cannot supersede itself")
        for key in ("evidence_digest", "code_digest", "launch_digest"):
            digest_value(getattr(self, key))
        if self.purpose != "RECONCILE_ONLY":
            raise ValueError("Reconciliation-only purpose required")
        if type(self.base) is not str:
            raise ValueError("Canonical reconciliation base required")
        path = Path(self.base)
        if (
            type(self.base) is not str or not path.is_absolute()
            or str(path) != self.base or ".." in path.parts or "\x00" in self.base
        ):
            raise ValueError("Canonical reconciliation base required")
        if self.worker_unit != f"hws-stage8-davis-clone@{self.execution_id}.service":
            raise ValueError("Reconciliation worker unit mismatch")
        if type(self.starting_batch) is not int or self.starting_batch <= 0:
            raise ValueError("Positive reconciliation boundary required")
        if (
            type(self.identities) is not tuple or len(self.identities) != 3
            or any(type(pair) is not tuple or len(pair) != 2 for pair in self.identities)
            or any(type(n) is not int or n <= 0 for pair in self.identities for n in pair)
        ):
            raise ValueError("Pinned reconciliation identities required")
        if (
            type(self.issued_at) is not int or type(self.expires_at) is not int
            or not 0 < self.expires_at - self.issued_at <= 3600
        ):
            raise ValueError("Bounded reconciliation expiry required")
        if self.action not in ("COMPLETE", "FAILED", "ABORT_NO_BATCH"):
            raise ValueError("Invalid reconciliation action")
        if self.action == "COMPLETE":
            if type(self.batch_id) is not int or self.batch_id <= self.starting_batch:
                raise ValueError("Complete reconciliation batch required")
        elif self.batch_id is not None:
            raise ValueError("No-batch reconciliation cannot name a batch")

    def as_dict(self):
        value = asdict(self)
        value["identities"] = [list(pair) for pair in self.identities]
        return value

    @property
    def digest(self):
        return canonical_digest(self.as_dict())

    def require_current(self, boot_id, code_digest):
        if (
            not self.issued_at <= time.time() < self.expires_at
            or boot_id != self.grant_boot_id or code_digest != self.code_digest
        ):
            raise RuntimeError("Reconciliation grant stale or identity changed")


def parse_reconciliation_grant(content):
    value = strict_json(content)
    if type(value) is not dict or set(value) != set(ReconciliationGrant.__dataclass_fields__):
        raise ValueError("Reconciliation grant fields invalid")
    pairs = value["identities"]
    if type(pairs) is not list or any(type(pair) is not list for pair in pairs):
        raise ValueError("Reconciliation identities invalid")
    value["identities"] = tuple(tuple(pair) for pair in pairs)
    return ReconciliationGrant(**value)


def _trusted_directories(root):
    for path in (root, *root.parents):
        if path.is_symlink():
            raise RuntimeError("Symlinked reconciliation ledger prohibited")
        ancestor = path.lstat()
        if (
            not stat.S_ISDIR(ancestor.st_mode) or ancestor.st_uid != 0
            or (ancestor.st_mode & 0o022 and not ancestor.st_mode & stat.S_ISVTX)
        ):
            raise RuntimeError("Untrusted reconciliation ledger ancestor")


def _root_directory():
    root = Path(LEDGER_ROOT)
    _trusted_directories(root)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (0, 1000)
        or stat.S_IMODE(info.st_mode) != 0o750
    ):
        raise RuntimeError("Invalid reconciliation ledger directory")
    return root, (info.st_dev, info.st_ino)


def _root_read(path, mode, *, gid=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info, current = os.fstat(fd), path.lstat()
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0
            or (gid is not None and info.st_gid != gid)
            or stat.S_IMODE(info.st_mode) != mode
            or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
            or not stat.S_ISREG(current.st_mode)
        ):
            raise RuntimeError("Invalid root reconciliation artifact")
        with os.fdopen(fd, "r", closefd=False) as handle:
            content = handle.read(65537)
        if len(content) > 65536:
            raise RuntimeError("Oversized reconciliation artifact")
        return content
    finally:
        os.close(fd)


def _ledger(grant):
    if type(grant) is not ReconciliationGrant:
        raise ValueError("Typed reconciliation grant required")
    root, identity = _root_directory()
    generation = _root_read(root / "generation", 0o640, gid=1000)
    if generation not in (grant.generation, grant.generation + "\n"):
        raise RuntimeError("Reconciliation ledger generation mismatch")
    if grant.supersedes is not None:
        _require_burned_marker(root / (grant.supersedes + ".json"))
    if _root_directory()[1] != identity:
        raise RuntimeError("Reconciliation ledger identity changed")
    return root, identity


def _require_burned_marker(path):
    """A partial exclusive root marker burns its UUID too; it grants no permission."""
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        info, current = os.fstat(fd), path.lstat()
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != 0 or info.st_gid not in (0, 1000)
            or stat.S_IMODE(info.st_mode) not in (0o600, 0o640)
            or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise RuntimeError("Invalid superseded root consumption marker")
    finally:
        os.close(fd)


def _validate_receipt(value):
    if type(value) is not dict or set(value) != {
        "version", "operation_id", "grant_digest", "generation",
        "invocation_id", "boot_id", "launch_digest", "code_digest",
    } or type(value["version"]) is not int or value["version"] != 1:
        raise RuntimeError("Invalid reconciliation receipt schema")
    try:
        for key in ("operation_id", "generation", "invocation_id", "boot_id"):
            canonical_uuid(value[key])
        for key in ("grant_digest", "launch_digest", "code_digest"):
            digest_value(value[key])
    except ValueError as exc:
        raise RuntimeError("Invalid reconciliation receipt identity") from exc


def check_root_reconciliation_grant(grant):
    _trusted_directories(RECONCILIATION_GRANTS)
    source = RECONCILIATION_GRANTS / f"stage8-reconciliation-{grant.operation_id}.json"
    original = parse_reconciliation_grant(_root_read(source, 0o600))
    if original.digest != grant.digest:
        raise RuntimeError("Root reconciliation grant does not match credential")


def _receipt(grant, invocation_id, boot_id, code_digest, launch_digest):
    canonical_uuid(invocation_id)
    grant.require_current(boot_id, code_digest)
    if launch_digest != grant.launch_digest:
        raise RuntimeError("Reconciliation launch policy changed")
    return dict(
        version=1, operation_id=grant.operation_id, grant_digest=grant.digest,
        generation=grant.generation, invocation_id=invocation_id, boot_id=boot_id,
        launch_digest=launch_digest, code_digest=code_digest,
    )


def burn_reconciliation_grant(grant, *, invocation_id, boot_id, code_digest, launch_digest):
    if os.geteuid() != 0:
        raise RuntimeError("Root reconciliation preflight required")
    root, identity = _ledger(grant)
    receipt = _receipt(grant, invocation_id, boot_id, code_digest, launch_digest)
    fd = os.open(root / (grant.operation_id + ".json"),
                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        data = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        while data:
            count = os.write(fd, data)
            if count <= 0:
                raise OSError("Incomplete reconciliation receipt write")
            data = data[count:]
        os.fchown(fd, 0, 1000)
        os.fchmod(fd, 0o640)
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if (os.fstat(directory).st_dev, os.fstat(directory).st_ino) != identity:
            raise RuntimeError("Reconciliation ledger replaced during consumption")
        os.fsync(directory)
    finally:
        os.close(directory)
    return verify_reconciliation_receipt(
        grant, invocation_id=invocation_id, boot_id=boot_id,
        code_digest=code_digest, launch_digest=launch_digest,
    )


def verify_reconciliation_receipt(grant, *, invocation_id, boot_id, code_digest, launch_digest):
    root, identity = _ledger(grant)
    expected = _receipt(grant, invocation_id, boot_id, code_digest, launch_digest)
    actual = strict_json(_root_read(root / (grant.operation_id + ".json"), 0o640, gid=1000))
    _validate_receipt(actual)
    if (
        type(actual) is not dict or canonical_digest(actual) != canonical_digest(expected)
        or _root_directory()[1] != identity
    ):
        raise RuntimeError("Reconciliation receipt identity mismatch")
    return actual


def parse_authorisation(content):
    """Parse clone-bound approval without granting execution permission."""
    lines = content.strip().splitlines()
    if (
        len(lines) != 3
        or lines[0] != EXPECTED
        or not lines[1].startswith("HWS_STAGE8_REHEARSAL_BASE=/")
        or not lines[2].startswith("HWS_STAGE8_AUTHORISATION_ID=")
    ):
        raise RuntimeError("Stage 8 clone recovery not authorised")
    base_text = lines[1].partition("=")[2]
    base = Path(base_text)
    authorisation_id = lines[2].partition("=")[2]
    try:
        canonical_id = str(UUID(authorisation_id))
    except ValueError as exc:
        raise RuntimeError("Stage 8 clone recovery not authorised: invalid UUID") from exc
    if canonical_id != authorisation_id:
        raise RuntimeError("Stage 8 clone recovery not authorised: noncanonical UUID")
    if (
        not base.is_absolute()
        or str(base) != base_text
        or ".." in base.parts
        or "\x00" in base_text
    ):
        raise RuntimeError("Stage 8 clone recovery not authorised: invalid directory")
    return base, authorisation_id


def check_authorisation(path=AUTHORISATION):
    path = Path(path)

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Invalid authorisation file")

    if info.st_uid != 0 or info.st_gid != 0:
        raise RuntimeError("Invalid authorisation ownership")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Invalid authorisation permissions")

    parse_authorisation(path.read_text())

    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorisation-file", type=Path, default=AUTHORISATION)
    args = parser.parse_args(argv)
    try:
        check_authorisation(args.authorisation_file)
    except (OSError, RuntimeError):
        print("STAGE 8 CLONE RECOVERY: DISABLED")
        return 1

    print("STAGE 8 CLONE RECOVERY: AUTHORISED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
