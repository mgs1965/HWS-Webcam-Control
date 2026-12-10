#!/usr/bin/env python3
"""Rollback-aware Stage 8 deployment installer.

Never starts, enables or stops services, never touches the shared engine lock,
never contacts the network. Dry-run unless --apply is given.
"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

PYTHON_DESTINATION = Path("/opt/hws-recovery")
UNIT_DESTINATION_DIR = Path("/etc/systemd/system")
UNIT_SOURCE = "hws-stage8-davis-clone.service"
UNIT_TARGET_NAME = "hws-stage8-davis-clone@.service"
INVENTORY = "stage8-deployment-inventory.txt"
MANIFEST = "hws-stage8-deployment-manifest.txt"
ENGINE_LOCK = Path("/mnt/weathercam/meteobridge-analysis/sqlite-v3-recovery.lock")
STAGED_COUNT, ROLLBACK_COUNT, TOTAL_COUNT = 16, 10, 44
FILE_MODE = 0o644
SHA_RE = re.compile(r"[0-9a-f]{64}")


class InstallError(RuntimeError):
    pass


def sha256_file(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def check_regular(path, label, uid=None, gid=None, mode=None):
    """Reject missing, symlinked, non-regular or hard-linked files."""
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise InstallError(f"Missing {label}: {path}") from None
    if stat.S_ISLNK(info.st_mode):
        raise InstallError(f"Symlinked {label} prohibited: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise InstallError(f"Non-regular {label}: {path}")
    if info.st_nlink != 1:
        raise InstallError(f"Hard-linked {label} prohibited: {path}")
    if uid is not None and (info.st_uid, info.st_gid) != (uid, gid):
        raise InstallError(f"Invalid ownership on {label}: {path}")
    if mode is not None and stat.S_IMODE(info.st_mode) != mode:
        raise InstallError(f"Invalid mode on {label}: {path}")


def check_directory(path, label):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise InstallError(f"Missing {label}: {path}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise InstallError(f"{label} must be a real directory: {path}")


def parse_inventory(path):
    sections = {"STAGED FILES": {}, "ROLLBACK FILES": {}}
    current = None
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line == "STAGE 8 DEPLOYMENT INVENTORY":
            continue
        if line in sections:
            current = sections[line]
            continue
        parts = line.split()
        if current is None or len(parts) != 2 or not SHA_RE.fullmatch(parts[1]):
            raise InstallError(f"Malformed inventory line: {line}")
        name, digest = parts
        if Path(name).name != name or name in current:
            raise InstallError(f"Invalid or duplicate inventory entry: {name}")
        current[name] = digest
    staged, rollback = sections["STAGED FILES"], sections["ROLLBACK FILES"]
    if len(staged) != STAGED_COUNT or len(rollback) != ROLLBACK_COUNT:
        raise InstallError("Inventory must list 16 staged and 10 rollback files")
    if not set(rollback) <= set(staged) or UNIT_SOURCE in rollback:
        raise InstallError("Rollback files must be a subset of staged Python/manifest files")
    return staged, rollback


def parse_manifest(path):
    entries = [
        line.strip() for line in Path(path).read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(entries) != len(set(entries)) or len(entries) != TOTAL_COUNT:
        raise InstallError("Manifest must list 44 unique deployment files")
    return entries


def target_name(name):
    return UNIT_TARGET_NAME if name == UNIT_SOURCE else name


def build_plan(staging, rollback_dir, inventory_path, manifest_path):
    staged, rollback = parse_inventory(inventory_path)
    manifest = parse_manifest(manifest_path)
    if not set(staged) <= set(manifest):
        raise InstallError("Staged files outside the approved manifest")
    preserved = [n for n in manifest if n not in staged]
    if len(preserved) != TOTAL_COUNT - STAGED_COUNT:
        raise InstallError("Expected 28 preserved deployment files")
    for name in (*staged, *preserved):
        if (
            Path(name).name != name
            or name in (".", "..")
            or name.endswith(".lock")
            or Path(name).name == ENGINE_LOCK.name
        ) or (
            Path(target_name(name)) == ENGINE_LOCK
        ):
            raise InstallError(f"Lock files must never be deployed: {name}")
    return {
        "staged": staged,
        "rollback": rollback,
        "preserved": preserved,
        "new": [n for n in staged if n not in rollback],
        "replaced": list(rollback),
        "manifest": manifest,
    }


def dest_path(name, py_dir, unit_dir):
    return (Path(unit_dir) if name == UNIT_SOURCE else Path(py_dir)) / target_name(name)


def preflight(plan, staging, rollback_dir, py_dir, unit_dir, uid=0, gid=0):
    """Recalculate every hash and validate all inputs before any write."""
    staging, rollback_dir = Path(staging), Path(rollback_dir)
    for directory, label in (
        (staging, "staging directory"), (rollback_dir, "rollback directory"),
        (py_dir, "Python destination"), (unit_dir, "unit destination"),
    ):
        check_directory(directory, label)
    for name, expected in plan["staged"].items():
        check_regular(staging / name, "staged file")
        if sha256_file(staging / name) != expected:
            raise InstallError(f"Staged file hash mismatch: {name}")
    for name, expected in plan["rollback"].items():
        check_regular(rollback_dir / name, "rollback file")
        if sha256_file(rollback_dir / name) != expected:
            raise InstallError(f"Rollback file hash mismatch: {name}")
        target = dest_path(name, py_dir, unit_dir)
        check_regular(target, "deployed file")
        if sha256_file(target) != expected:
            raise InstallError(f"Deployed file differs from rollback copy: {name}")
    for name in plan["new"]:
        if os.path.lexists(dest_path(name, py_dir, unit_dir)):
            raise InstallError(f"New deployment target already exists: {name}")
    preserved = {}
    for name in plan["preserved"]:
        target = dest_path(name, py_dir, unit_dir)
        check_regular(target, "preserved file", uid, gid, FILE_MODE)
        preserved[name] = sha256_file(target)
    legacy = Path(unit_dir) / UNIT_SOURCE
    legacy_hash = None
    if os.path.lexists(legacy):
        check_regular(legacy, "legacy service")
        legacy_hash = sha256_file(legacy)
    return {"preserved": preserved, "legacy": legacy_hash}


def _fsync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_install(source, target, expected_sha, uid, gid):
    """Copy to an exclusive temp file beside the target, verify, then os.replace."""
    target = Path(target)
    temp = target.with_name(f".{target.name}.installing.{os.getpid()}")
    data = Path(source).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise InstallError(f"Source changed during installation: {source}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        try:
            os.write(fd, data)
            os.fchown(fd, uid, gid)
            os.fchmod(fd, FILE_MODE)
            os.fsync(fd)
        finally:
            os.close(fd)
        if sha256_file(temp) != expected_sha:
            raise InstallError(f"Temporary file verification failed: {target}")
        os.replace(temp, target)
    except BaseException:
        if os.path.lexists(temp):
            os.unlink(temp)
        raise
    _fsync_dir(target.parent)


def rollback(plan, rollback_dir, py_dir, unit_dir, uid=0, gid=0, installed_new=None):
    """Restore the nine replaced files from rollback copies; remove newly added files.

    Does not touch preserved files, the legacy service or the engine lock, and
    does not run any service command.
    """
    rollback_dir = Path(rollback_dir)
    for name, digest in plan["rollback"].items():
        check_regular(rollback_dir / name, "rollback file")
        if sha256_file(rollback_dir / name) != digest:
            raise InstallError(f"Rollback file hash mismatch: {name}")
    for name, digest in plan["rollback"].items():
        target = dest_path(name, py_dir, unit_dir)
        if os.path.lexists(target) and sha256_file(target) == digest:
            continue
        atomic_install(rollback_dir / name, target, digest, uid, gid)
    for name in (plan["new"] if installed_new is None else installed_new):
        target = dest_path(name, py_dir, unit_dir)
        if os.path.lexists(target):
            check_regular(target, "newly installed file")
            if sha256_file(target) != plan["staged"][name]:
                raise InstallError(f"Refusing to delete unexpected file: {name}")
            os.unlink(target)
    _fsync_dir(py_dir)
    _fsync_dir(unit_dir)


def verify_deployment(plan, before, py_dir, unit_dir, uid=0, gid=0):
    """Verify all 44 deployed artifacts."""
    checked = 0
    for name, digest in plan["staged"].items():
        target = dest_path(name, py_dir, unit_dir)
        check_regular(target, "deployed file", uid, gid, FILE_MODE)
        if sha256_file(target) != digest:
            raise InstallError(f"Deployed hash mismatch: {name}")
        checked += 1
    for name, digest in before["preserved"].items():
        target = dest_path(name, py_dir, unit_dir)
        check_regular(target, "preserved file", uid, gid, FILE_MODE)
        if sha256_file(target) != digest:
            raise InstallError(f"Preserved file changed: {name}")
        checked += 1
    if checked != TOTAL_COUNT:
        raise InstallError(f"Verified {checked} artifacts, expected {TOTAL_COUNT}")
    legacy = Path(unit_dir) / UNIT_SOURCE
    if before["legacy"] is not None:
        check_regular(legacy, "legacy service")
        if sha256_file(legacy) != before["legacy"]:
            raise InstallError("Legacy service was modified")
    elif os.path.lexists(legacy):
        raise InstallError("Legacy service appeared unexpectedly")
    return checked


def install(source_root, staging, rollback_dir, py_dir=PYTHON_DESTINATION,
            unit_dir=UNIT_DESTINATION_DIR, uid=0, gid=0, apply=False):
    source_root = Path(source_root)
    plan = build_plan(staging, rollback_dir, source_root / INVENTORY, source_root / MANIFEST)
    before = preflight(plan, staging, rollback_dir, py_dir, unit_dir, uid, gid)
    if not apply:
        return {"applied": False, "plan": plan}
    done_new = []
    try:
        for name, digest in plan["staged"].items():
            target = dest_path(name, py_dir, unit_dir)
            if name in plan["new"]:
                if os.path.lexists(target):
                    raise InstallError(f"Unexpected existing target: {name}")
                # Track before replacing: a failure after os.replace() must still roll back.
                done_new.append(name)
            else:
                check_regular(target, "replacement target")
                if sha256_file(target) not in (digest, plan["rollback"][name]):
                    raise InstallError(f"Unexpected replacement target: {name}")
            atomic_install(Path(staging) / name, target, digest, uid, gid)
        verify_deployment(plan, before, py_dir, unit_dir, uid, gid)
    except BaseException as exc:
        try:
            rollback(plan, rollback_dir, py_dir, unit_dir, uid, gid, done_new)
        except Exception as rb_exc:
            raise InstallError(f"Install failed ({exc}); ROLLBACK FAILED: {rb_exc}") from exc
        raise InstallError(f"Install failed and was rolled back: {exc}") from exc
    return {"applied": True, "plan": plan, "verified": TOTAL_COUNT}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--staging", type=Path, required=True)
    parser.add_argument("--rollback-dir", type=Path, required=True)
    parser.add_argument("--python-destination", type=Path, default=PYTHON_DESTINATION)
    parser.add_argument("--unit-destination", type=Path, default=UNIT_DESTINATION_DIR)
    parser.add_argument("--rollback", action="store_true",
                        help="restore the ten rollback files and remove the six new files")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.rollback:
            if not args.apply:
                print("Rollback dry-run only; add --apply.")
                return 0
            plan = build_plan(args.staging, args.rollback_dir,
                              args.source_root / INVENTORY, args.source_root / MANIFEST)
            rollback(plan, args.rollback_dir, args.python_destination, args.unit_destination)
            print("Rollback complete; no services were started or enabled.")
            return 0
        result = install(args.source_root, args.staging, args.rollback_dir,
                         args.python_destination, args.unit_destination, apply=args.apply)
    except (OSError, InstallError) as exc:
        print(f"Stage 8 installation rejected: {exc}", file=sys.stderr)
        return 1
    if result["applied"]:
        print(f"Installed 16 files; verified {result['verified']} artifacts. "
              "No services started or enabled.")
    else:
        print("Preflight passed for 16 staged and 10 rollback files; dry-run, nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
