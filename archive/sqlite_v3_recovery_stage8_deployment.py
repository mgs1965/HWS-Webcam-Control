#!/usr/bin/env python3
"""Read-only validation of Stage 8 deployment sources and local import closure."""

import argparse
import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path
import stat
import sys

PYTHON_DESTINATION = Path("/opt/hws-recovery")
UNIT_SOURCE = "hws-stage8-davis-clone.service"
UNIT_DESTINATION = Path("/etc/systemd/system/hws-stage8-davis-clone@.service")
MANIFEST = "hws-stage8-deployment-manifest.txt"
ENGINE = "recover_live_meteobridge_minutes_v2.py"
ENGINE_LOCK = Path("/mnt/weathercam/meteobridge-analysis/sqlite-v3-recovery.lock")
SOURCE_ONLY_INSTALLER = "sqlite_v3_recovery_stage8_installer.py"
RECONCILIATION_PREREQUISITES = (
    "trusted /usr/bin/busctl with the reviewed system-bus JSON/API contract",
    "root PID-1 systemd, unified cgroup v2 and nondelegated protected containment",
    "separately revoked exact execution grant and no pending execution-unit jobs",
    "provisioned root-owned reconciliation ledger, generation and group-readable receipts",
    "reviewed transient reconciliation service outside the execution cgroup",
    "separate current-boot purpose-bound grant and root preflight consumption",
    "separate approval for host capability preflight, provisioning and any activation",
)


@dataclass(frozen=True)
class ArtifactRequirement:
    target: Path
    uid: int = 0
    gid: int = 0
    mode: int = 0o644
    directory: bool = False
    sha256: str | None = None


def validate_artifact_metadata(path, requirement):
    """Check a staged artifact against its deployment policy without modifications."""
    path = Path(path)
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise RuntimeError(f"Symbolic-link deployment artifact prohibited: {path}")
    info = path.lstat()
    expected_type = stat.S_ISDIR if requirement.directory else stat.S_ISREG
    if not expected_type(info.st_mode):
        raise RuntimeError(f"Invalid deployment artifact type: {path}")
    if not requirement.directory and info.st_nlink != 1:
        raise RuntimeError(f"Hard-linked deployment artifact prohibited: {path}")
    if (info.st_uid, info.st_gid) != (requirement.uid, requirement.gid):
        raise RuntimeError(f"Invalid deployment ownership: {path}")
    if stat.S_IMODE(info.st_mode) != requirement.mode:
        raise RuntimeError(f"Invalid deployment permissions: {path}")
    if requirement.sha256 is not None:
        if hashlib.sha256(path.read_bytes()).hexdigest() != requirement.sha256:
            raise RuntimeError(f"Deployment artifact fingerprint mismatch: {path}")


def validate_staging_metadata(result, staging_root):
    staging_root = Path(staging_root)
    if not staging_root.is_absolute() or staging_root.resolve() == Path("/"):
        raise RuntimeError("Explicit isolated staging root required")
    for requirement in (*result["directories"], *result["requirements"].values()):
        path = staging_root / requirement.target.relative_to("/")
        validate_artifact_metadata(path, requirement)


def path_constant(tree, name):
    values = [
        node.value for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    ]
    if (
        len(values) != 1
        or not isinstance(values[0], ast.Call)
        or not isinstance(values[0].func, ast.Name)
        or values[0].func.id != "Path"
        or len(values[0].args) != 1
    ):
        raise RuntimeError(f"Unverifiable deployment path constant: {name}")
    return Path(ast.literal_eval(values[0].args[0]))


def local_dependencies(source_root, filename):
    tree = ast.parse((source_root / filename).read_text(), filename=filename)
    dependencies = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module is None:
                raise RuntimeError(f"Unsupported relative deployment import in {filename}")
            modules = [node.module]
        else:
            continue
        for module in modules:
            top = module.partition(".")[0]
            dependency = f"{top}.py"
            if (source_root / dependency).is_file():
                dependencies.add(dependency)
            elif top not in sys.stdlib_module_names:
                raise RuntimeError(f"Unresolved deployment import: {filename}: {module}")
    return dependencies


def source_fingerprints(source_root=None, manifest_path=None, *, installed=False):
    """Hash every manifest byte afresh without importing or executing its sources."""
    source_root = Path(source_root) if source_root is not None else Path(__file__).parent
    manifest_path = Path(manifest_path) if manifest_path is not None else source_root / MANIFEST
    entries = [
        line.strip() for line in manifest_path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(entries) != len(set(entries)):
        raise RuntimeError("Duplicate deployment manifest entry")
    for name in entries:
        if Path(name).name != name or not (
            name.endswith(".py") or name in (UNIT_SOURCE, MANIFEST)
        ):
            raise RuntimeError(f"Invalid deployment source: {name}")
        path = UNIT_DESTINATION if installed and name == UNIT_SOURCE else source_root / name
        if not path.is_file():
            raise RuntimeError(f"Deployment source missing: {name}")
    return {
        name: hashlib.sha256((
            UNIT_DESTINATION if installed and name == UNIT_SOURCE else source_root / name
        ).read_bytes()).hexdigest()
        for name in entries
    }


def validate_manifest(source_root=None, manifest_path=None, *, installed=False):
    """Return verified source-to-destination mappings; never import recovery code."""
    source_root = Path(source_root) if source_root is not None else Path(__file__).parent
    fingerprints = source_fingerprints(source_root, manifest_path, installed=installed)
    entries = list(fingerprints)
    # Exclude operator tooling only as a root; imported dependencies remain required.
    pending = {
        path.name for path in source_root.glob("sqlite_v3_recovery_stage8_*.py")
        if path.name != SOURCE_ONLY_INSTALLER
    }
    if "sqlite_v3_recovery_stage8_service.py" not in pending:
        raise RuntimeError("Stage 8 service entrypoint missing")
    pending.add(ENGINE)
    required = {UNIT_SOURCE, MANIFEST}
    dependencies = {}
    while pending:
        name = pending.pop()
        if name in required:
            continue
        if not (source_root / name).is_file():
            raise RuntimeError(f"Deployment dependency missing: {name}")
        required.add(name)
        dependencies[name] = local_dependencies(source_root, name)
        pending.update(dependencies[name] - required)
    missing = required - set(entries)
    if missing:
        raise RuntimeError(f"Incomplete deployment manifest: {', '.join(sorted(missing))}")
    unexpected = set(entries) - required
    if unexpected:
        raise RuntimeError(f"Unrelated deployment sources: {', '.join(sorted(unexpected))}")
    tree = ast.parse((source_root / "sqlite_v3_recovery_stage8_subprocess.py").read_text())
    hashes = [
        ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "EXPECTED_HASH"
                for target in node.targets)
    ]
    if hashes != [hashlib.sha256((source_root / ENGINE).read_bytes()).hexdigest()]:
        raise RuntimeError("Deployment engine does not match trusted fingerprint")
    engine_tree = ast.parse((source_root / ENGINE).read_text())
    if (
        path_constant(engine_tree, "RECOVERY_LOCK") != ENGINE_LOCK
        or path_constant(tree, "ENGINE_LOCK") != ENGINE_LOCK
    ):
        raise RuntimeError("Engine and Stage 8 guard lock paths do not match")
    unit_source = UNIT_DESTINATION if installed else source_root / UNIT_SOURCE
    unit_lines = unit_source.read_text().splitlines()
    writable = [line.partition("=")[2] for line in unit_lines if line.startswith("ReadWritePaths=")]
    if writable != [
        "/mnt/weathercam/meteobridge-analysis/hws-stage8-rehearsal-%i",
        str(ENGINE_LOCK),
    ] or f"AssertPathExists={ENGINE_LOCK}" not in unit_lines:
        raise RuntimeError("Service template must bind only the existing shared engine lock")
    service_settings = {}
    section = None
    for raw in unit_lines:
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line
        elif section == "[Service]" and line and not line.startswith(("#", ";")) and "=" in line:
            key, value = line.split("=", 1)
            service_settings.setdefault(key.strip(), []).append(value.strip())
    for setting in (
        "Delegate=no", "ProtectControlGroups=yes", "CapabilityBoundingSet=",
        "AmbientCapabilities=", "NoNewPrivileges=yes", "KillMode=control-group", "Restart=no",
    ):
        key, value = setting.split("=", 1)
        if service_settings.get(key) != [value]:
            raise RuntimeError(f"Service containment hardening missing/ambiguous: {setting}")
    targets = {
        name: UNIT_DESTINATION if name == UNIT_SOURCE else PYTHON_DESTINATION / name
        for name in sorted(required)
    }
    requirements = {
        name: ArtifactRequirement(
            target=target,
            sha256=fingerprints[name],
        )
        for name, target in targets.items()
    }
    return {
        "targets": targets,
        "dependencies": dependencies,
        "requirements": requirements,
        "directories": (
            ArtifactRequirement(PYTHON_DESTINATION, mode=0o755, directory=True),
            ArtifactRequirement(UNIT_DESTINATION.parent, mode=0o755, directory=True),
        ),
        "reconciliation_prerequisites": RECONCILIATION_PREREQUISITES,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--staging-root", type=Path)
    args = parser.parse_args(argv)
    try:
        result = validate_manifest(args.source_root)
        if args.staging_root is not None:
            validate_staging_metadata(result, args.staging_root)
    except (OSError, RuntimeError, SyntaxError, ValueError) as exc:
        print(f"Stage 8 deployment rejected: {exc}", file=sys.stderr)
        return 1
    for source, target in result["targets"].items():
        policy = result["requirements"][source]
        print(f"{source} -> {target} [UID/GID {policy.uid}:{policy.gid}, mode {policy.mode:04o}]")
    print(f"Verified {len(result['targets'])} deployment sources; no files copied.")
    for prerequisite in result["reconciliation_prerequisites"]:
        print(f"Reconciliation prerequisite (NOT probed): {prerequisite}")
    if args.staging_root is None:
        print("Ownership/permissions are requirements, not verified installed metadata.")
    else:
        print("Staged ownership, permissions and artifact fingerprints verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
