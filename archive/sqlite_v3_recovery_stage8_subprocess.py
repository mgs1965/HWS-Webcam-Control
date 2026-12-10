#!/usr/bin/env python3
"""Stage 8 guarded recovery subprocess.

Real subprocess execution requires explicit activation, service authorisation
and a previously consumed single-use attempt claim.
"""

import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlite_v3_recovery_stage8_config import (
    require_config, APPROVED_HOUR, APPROVED_SENSOR,
)
from sqlite_v3_recovery_stage7_worker_finalise import (
    validate_lock_lease,
)
from sqlite_v3_recovery_stage8_registered import validate_registered_stage8

EXECUTION_ENABLED = False

ENGINE = Path(
    "/opt/hws-recovery/recover_live_meteobridge_minutes_v2.py"
)
ENGINE_LOCK = Path(
    "/mnt/weathercam/meteobridge-analysis/sqlite-v3-recovery.lock"
)

EXPECTED_HASH = (
    "c68c63d88d01ba75a62470b9ebf04478"
    "bc23828a68fed83787190aa85c6c328e"
)

BUSCTL = Path("/usr/bin/busctl")
CGROUP_ROOT = Path("/sys/fs/cgroup")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
EXECUTION_GRANTS = Path("/etc/weathercam")
_UNIT = re.compile(
    r"(?:hws-stage8-davis-clone@|hws-stage8-reconcile-)"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.service"
)


@dataclass(frozen=True)
class SupervisorSnapshot:
    boot_id: str
    bus_id: str
    manager_owner: str
    unit: str
    invocation_id: str
    cgroup: str
    cgroup_identity: tuple | None
    populated: int | None
    main_pid: int
    control_pid: int
    active_state: str
    sub_state: str
    policy_digest: str
    launch_digest: str


def reconciliation_launch_spec(grant):
    service = "/opt/hws-recovery/sqlite_v3_recovery_stage8_service.py"
    arguments = [
        f"--rehearsal-base={grant.base}", f"--authorisation-id={grant.execution_id}",
        f"--lock-path={grant.base}/stage8-execution.lock",
        f"--operation-id={grant.operation_id}",
    ]
    return {
        "unit": f"hws-stage8-reconcile-{grant.operation_id}.service",
        "start": ["/usr/bin/python3", "-E", "-s", "-B", service, "--reconcile-only", *arguments],
        "preflight": [
            "/usr/bin/python3", "-E", "-s", "-B", service, "--reconciliation-preflight", *arguments,
        ],
        "credential": [
            "stage8-reconciliation-authorisation",
            f"/etc/weathercam/stage8-reconciliation-{grant.operation_id}.json",
        ],
        "writable": [grant.base, "/var/lib/hws-recovery/stage8-reconciliation-claims"],
    }


class SystemdSupervisor:
    """Read-only, authenticated system-bus and hierarchical cgroup-v2 witness."""

    fixture = False

    def boot_id(self):
        from sqlite_v3_recovery_stage8_authorisation import canonical_uuid
        return canonical_uuid(BOOT_ID.read_text().strip())

    def _call(self, destination, path, interface, method, signature, arguments, reply_type):
        import subprocess
        from sqlite_v3_recovery_stage8_authorisation import strict_json, _trusted_directories

        bus_queries = {
            "GetId": ("", "s", ()),
            "GetNameOwner": ("s", "s", ("org.freedesktop.systemd1",)),
        }
        permitted = (
            destination == "org.freedesktop.DBus" and path == "/org/freedesktop/DBus"
            and interface == "org.freedesktop.DBus"
            and (
                bus_queries.get(method) == (signature, reply_type, tuple(arguments))
                or (
                    method in ("GetConnectionUnixUser", "GetConnectionUnixProcessID")
                    and signature == "s" and reply_type == "u" and len(arguments) == 1
                    and type(arguments[0]) is str
                    and re.fullmatch(r":[0-9]+\.[0-9]+", arguments[0])
                )
            )
        ) or (
            re.fullmatch(r":[0-9]+\.[0-9]+", destination) is not None
            and (
                (
                    path == "/org/freedesktop/systemd1"
                    and interface == "org.freedesktop.systemd1.Manager"
                    and (
                        (method == "ListJobs" and not signature and not arguments
                         and reply_type == "a(usssoo)")
                        or (method == "GetUnit" and signature == "s" and reply_type == "o"
                            and len(arguments) == 1 and _UNIT.fullmatch(arguments[0]))
                    )
                )
                or (
                    re.fullmatch(r"/org/freedesktop/systemd1/unit/[A-Za-z0-9_]+", path)
                    and interface == "org.freedesktop.DBus.Properties"
                    and method == "GetAll" and signature == "s" and reply_type == "a{sv}"
                    and tuple(arguments) in (
                        ("org.freedesktop.systemd1.Unit",),
                        ("org.freedesktop.systemd1.Service",),
                    )
                )
            )
        )
        if not permitted:
            raise RuntimeError("Only whitelisted read-only system-bus queries permitted")
        _trusted_directories(BUSCTL.parent)
        info = BUSCTL.lstat()
        if (
            BUSCTL.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022
            or not stat.S_ISREG(info.st_mode)
        ):
            raise RuntimeError("Regular trusted busctl executable required")
        command = [
            str(BUSCTL), "--system", "--json=short", "--no-pager", "--timeout=5s",
            "call", destination, path, interface, method,
        ]
        if signature:
            command.extend((signature, *arguments))
        try:
            result = subprocess.run(
                command, check=True, capture_output=True, text=True, timeout=6,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Read-only system-bus observation failed") from exc
        value = strict_json(result.stdout)
        if (
            type(value) is not dict or set(value) != {"type", "data"}
            or value["type"] != reply_type or type(value["data"]) is not list
            or len(value["data"]) != 1
        ):
            raise RuntimeError("Unsupported busctl JSON response")
        return value["data"][0]

    def _bus(self, method, signature="", *arguments, reply_type="s"):
        return self._call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            method, signature, arguments, reply_type,
        )

    def manager(self):
        owner = self._bus("GetNameOwner", "s", "org.freedesktop.systemd1")
        bus_id = self._bus("GetId")
        if (
            type(owner) is not str or not re.fullmatch(r":[0-9]+\.[0-9]+", owner)
            or type(bus_id) is not str or not re.fullmatch("[0-9a-f]{32}", bus_id)
        ):
            raise RuntimeError("Invalid system manager bus identity")
        uid = self._bus("GetConnectionUnixUser", "s", owner, reply_type="u")
        pid = self._bus("GetConnectionUnixProcessID", "s", owner, reply_type="u")
        if type(uid) is not int or uid != 0 or type(pid) is not int or pid != 1:
            raise RuntimeError("System manager is not root PID 1")
        return bus_id, owner

    def _manager_call(self, manager, method, signature="", *arguments, reply_type="o"):
        return self._call(
            manager[1], "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
            method, signature, arguments, reply_type,
        )

    def _properties(self, manager, unit):
        if type(unit) is not str or not _UNIT.fullmatch(unit):
            raise ValueError("Exact Stage 8 service unit required")
        path = self._manager_call(manager, "GetUnit", "s", unit)
        if type(path) is not str or not path.startswith("/org/freedesktop/systemd1/unit/"):
            raise RuntimeError("Invalid manager unit object")
        properties = {}
        for interface in ("org.freedesktop.systemd1.Unit", "org.freedesktop.systemd1.Service"):
            values = self._call(
                manager[1], path, "org.freedesktop.DBus.Properties",
                "GetAll", "s", (interface,), "a{sv}",
            )
            if type(values) is not dict:
                raise RuntimeError("Unsupported systemd property representation")
            for key, variant in values.items():
                if type(variant) is not dict or set(variant) != {"type", "data"}:
                    raise RuntimeError("Unsupported systemd property variant")
                if key in properties and properties[key] != variant["data"]:
                    raise RuntimeError("Ambiguous systemd property")
                properties[key] = variant["data"]
        return properties

    def _jobs(self, manager, unit):
        jobs = self._manager_call(manager, "ListJobs", reply_type="a(usssoo)")
        if type(jobs) is not list:
            raise RuntimeError("Unsupported systemd job list")
        for job in jobs:
            if (
                type(job) is not list or len(job) != 6
                or type(job[0]) is not int or type(job[1]) is not str
            ):
                raise RuntimeError("Invalid systemd job identity")
            if job[1] == unit:
                raise RuntimeError("Execution unit has a queued/control job")

    def activation_fence(self, run):
        from sqlite_v3_recovery_stage8_authorisation import _trusted_directories

        manager = self.manager()
        self._jobs(manager, run.worker_unit)
        grant = EXECUTION_GRANTS / f"stage8-clone-authorisation-{run.execution_id}.conf"
        _trusted_directories(EXECUTION_GRANTS)
        try:
            grant.lstat()
        except FileNotFoundError:
            pass
        else:
            raise RuntimeError("Exact execution grant has not been revoked")
        if self.manager() != manager:
            raise RuntimeError("System manager changed during activation fence")
        return manager

    @staticmethod
    def _commands(value):
        if type(value) is not list:
            raise RuntimeError("Invalid service command representation")
        commands = []
        for entry in value:
            if (
                type(entry) is not list or len(entry) < 3
                or type(entry[0]) is not str or type(entry[1]) is not list
                or any(type(arg) is not str for arg in entry[1])
                or entry[1][:1] != [entry[0]] or entry[2] is not False
            ):
                raise RuntimeError("Unsupported service command policy")
            commands.append(entry[1])
        return commands

    def _policy(self, properties, base, grant, unit):
        from sqlite_v3_recovery_stage8_authorisation import canonical_digest

        required = {
            "User": "mgs", "Group": "mgs", "UMask": 0o77, "Delegate": False,
            "NoNewPrivileges": True, "ProtectControlGroups": True,
            "CapabilityBoundingSet": 0, "AmbientCapabilities": 0,
            "KillMode": "control-group", "Restart": "no",
            "PrivateTmp": True, "ProtectSystem": "strict", "ProtectHome": "yes",
            "Type": "oneshot", "PrivateUsers": False, "DynamicUser": False,
            "RootDirectory": "", "RootImage": "",
        }
        for key, expected in required.items():
            if (
                key not in properties or type(properties[key]) is not type(expected)
                or properties[key] != expected
            ):
                raise RuntimeError(f"Unsafe effective containment property: {key}")
        policy = {key: properties[key] for key in required}
        if grant is not None:
            spec = reconciliation_launch_spec(grant)
            families = properties.get("RestrictAddressFamilies")
            if (
                self._commands(properties.get("ExecStart")) != [spec["start"]]
                or self._commands(properties.get("ExecStartPre")) != [spec["preflight"]]
                or properties.get("LoadCredential") != [spec["credential"]]
                or sorted(properties.get("ReadWritePaths", [])) != sorted(spec["writable"])
                or properties.get("EnvironmentFiles") != []
                or properties.get("Environment") != []
                or any(properties.get(key) != [] for key in (
                    "PassEnvironment", "LoadCredentialEncrypted", "SetCredential",
                    "SetCredentialEncrypted", "ExecCondition", "ExecStartPost",
                    "ExecStop", "ExecStopPost", "Sockets",
                ))
                or properties.get("StandardInput") != "null"
                or type(properties.get("FileDescriptorStoreMax")) is not int
                or properties["FileDescriptorStoreMax"] != 0
                or type(families) is not list or len(families) != 2
                or families[0] is not True or families[1] != ["AF_UNIX"]
                or properties.get("WorkingDirectory") != "/opt/hws-recovery"
                or any(name == "network-online.target" for name in (
                    *properties.get("After", []), *properties.get("Wants", []),
                    *properties.get("Requires", []), *properties.get("Requisite", []),
                    *properties.get("BindsTo", []),
                ))
            ):
                raise RuntimeError("Reconciliation service launch policy mismatch")
            launch_digest = canonical_digest(spec)
        else:
            execution_id = unit.removeprefix("hws-stage8-davis-clone@").removesuffix(".service")
            expected = [
                "/usr/bin/python3", "-B", "/opt/hws-recovery/sqlite_v3_recovery_stage8_service.py",
                f"--rehearsal-base={base}", f"--authorisation-id={execution_id}",
                f"--lock-path={base}/stage8-execution.lock",
            ]
            preflight = [
                "/usr/bin/python3", "-B",
                "/opt/hws-recovery/sqlite_v3_recovery_stage8_authorisation.py",
                f"--authorisation-file=/etc/weathercam/stage8-clone-authorisation-{execution_id}.conf",
            ]
            if (
                sorted(properties.get("ReadWritePaths", [])) != sorted([base, str(ENGINE_LOCK)])
                or self._commands(properties.get("ExecStart")) != [expected]
                or self._commands(properties.get("ExecStartPre")) != [preflight]
                or properties.get("LoadCredential") != [[
                    "stage8-authorisation",
                    f"/etc/weathercam/stage8-clone-authorisation-{execution_id}.conf",
                ]]
                or properties.get("EnvironmentFiles") != [["/etc/weathercam/dashboard.env", False]]
                or any(properties.get(key) != [] for key in (
                    "LoadCredentialEncrypted", "SetCredential", "SetCredentialEncrypted",
                    "ExecCondition", "ExecStartPost", "ExecStop", "ExecStopPost",
                ))
                or properties.get("RemainAfterExit") is not True
            ):
                raise RuntimeError("Execution containment/launch policy mismatch")
            launch_digest = canonical_digest({
                "start": self._commands(properties.get("ExecStart")),
                "base": base,
            })
        return canonical_digest(policy), launch_digest

    def _cgroup(self, path):
        import ctypes

        relative = Path(path)
        if (
            not relative.is_absolute() or str(relative) != path
            or ".." in relative.parts or path == "/"
        ):
            raise RuntimeError("Canonical service cgroup required")
        fd = os.open(CGROUP_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for candidate in (CGROUP_ROOT, *CGROUP_ROOT.parents):
                current = candidate.lstat()
                if (
                    candidate.is_symlink() or current.st_uid != 0
                    or (current.st_mode & 0o022 and not current.st_mode & stat.S_ISVTX)
                ):
                    raise RuntimeError("Untrusted cgroup filesystem path")
            buffer = ctypes.create_string_buffer(256)
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.fstatfs(fd, ctypes.byref(buffer)) != 0:
                raise OSError(ctypes.get_errno(), "Cannot inspect cgroup filesystem")
            if ctypes.c_long.from_buffer(buffer).value != 0x63677270:
                raise RuntimeError("Unified cgroup-v2 filesystem required")
            for part in relative.parts[1:]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
                info = os.fstat(fd)
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise RuntimeError("Delegated or writable cgroup prohibited")
            info = os.fstat(fd)
            identity = info.st_dev, info.st_ino
            event_fd = os.open("cgroup.events", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                events = os.read(event_fd, 4096).decode("ascii").splitlines()
            finally:
                os.close(event_fd)
            populated = [line.split()[1:] for line in events if line.startswith("populated ")]
            current = (CGROUP_ROOT / path.lstrip("/")).lstat()
            if (
                populated not in ([["0"]], [["1"]])
                or (current.st_dev, current.st_ino) != identity
            ):
                raise RuntimeError("Cgroup identity/events changed or unsupported")
            return identity, int(populated[0][0])
        finally:
            os.close(fd)

    def snapshot(self, unit, *, base, grant=None, require_cgroup=True):
        from sqlite_v3_recovery_stage8_authorisation import canonical_uuid

        boot = self.boot_id()
        manager = self.manager()
        properties = self._properties(manager, unit)
        invocation = properties.get("InvocationID")
        if (
            type(invocation) is not list or len(invocation) != 16
            or any(type(n) is not int or not 0 <= n <= 255 for n in invocation)
        ):
            raise RuntimeError("Invalid service invocation identity")
        invocation = canonical_uuid(str(UUID(bytes=bytes(invocation))))
        cgroup = properties.get("ControlGroup")
        if type(cgroup) is not str or (cgroup and Path(cgroup).name != unit):
            raise RuntimeError("Service cgroup/unit mismatch")
        for key in ("MainPID", "ControlPID"):
            if type(properties.get(key)) is not int or properties[key] < 0:
                raise RuntimeError("Invalid service process state")
        policy, launch = self._policy(properties, base, grant, unit)
        identity, populated = self._cgroup(cgroup) if require_cgroup else (None, None)
        if manager != self.manager() or boot != self.boot_id():
            raise RuntimeError("Manager or boot changed during observation")
        active, sub = properties.get("ActiveState"), properties.get("SubState")
        if type(active) is not str or type(sub) is not str:
            raise RuntimeError("Invalid service lifecycle state")
        return SupervisorSnapshot(
            boot, *manager, unit, invocation, cgroup, identity, populated,
            properties["MainPID"], properties["ControlPID"], active, sub, policy, launch,
        )

    def self_snapshot(self, unit, *, base, grant=None):
        state = self.snapshot(unit, base=base, grant=grant)
        membership = Path("/proc/self/cgroup").read_text().splitlines()
        if (
            membership != ["0::" + state.cgroup]
            or os.getpid() not in (state.main_pid, state.control_pid)
            or state.invocation_id == str(UUID(int=0))
            or state.populated != 1
            or state.active_state not in ("activating", "active")
            or state.sub_state not in ("start-pre", "start", "running")
        ):
            raise RuntimeError("Caller does not belong to exact service invocation")
        if grant is not None:
            allowed = {
                "PATH", "LANG", "LANGUAGE", "HOME", "USER", "LOGNAME", "SHELL",
                "INVOCATION_ID", "CREDENTIALS_DIRECTORY", "JOURNAL_STREAM",
                "SYSTEMD_EXEC_PID", "TERM",
            }
            if (
                any(key not in allowed and not key.startswith("LC_") for key in os.environ)
                or os.environ.get("INVOCATION_ID") != UUID(state.invocation_id).hex
                or not os.environ.get("CREDENTIALS_DIRECTORY")
            ):
                raise RuntimeError("Reconciliation service environment is not minimal/bound")
        return state


SUPERVISOR_FACTORY = SystemdSupervisor


def supervisor(config):
    provider = SUPERVISOR_FACTORY()
    if type(provider) is not SystemdSupervisor:
        require_config(config).require_fixture()
        if provider.fixture is not True:
            raise RuntimeError("Explicit fixture-only supervisor required")
    return provider


def capture_worker_run(config, starting_batch):
    from sqlite_v3_recovery_stage8_config import WorkerRun, reconciliation_code_digest
    from sqlite_v3_recovery_stage8_deployment import PYTHON_DESTINATION, validate_manifest

    source = Path(__file__).parent
    validate_manifest(source, installed=source == PYTHON_DESTINATION)
    provider = supervisor(config)
    unit = f"hws-stage8-davis-clone@{config.authorisation_id}.service"
    state = provider.self_snapshot(unit, base=str(config.base))
    return WorkerRun(
        1, str(uuid4()), config.authorisation_id, str(config.base), config._identities,
        starting_batch, reconciliation_code_digest(), EXPECTED_HASH,
        state.boot_id, unit, state.invocation_id, state.bus_id, state.manager_owner,
        state.cgroup, state.cgroup_identity, state.policy_digest, provider.fixture,
    )


def validate_worker_binding(config, run):
    provider = supervisor(config)
    state = provider.self_snapshot(run.worker_unit, base=run.base)
    if (
        provider.fixture != run.fixture
        or (state.boot_id, state.bus_id, state.manager_owner, state.invocation_id,
            state.cgroup, state.cgroup_identity, state.policy_digest) != (
            run.worker_boot_id, run.bus_id, run.manager_owner, run.worker_invocation_id,
            run.cgroup, run.cgroup_identity, run.policy_digest,
        )
    ):
        raise RuntimeError("Worker identity changed before launch")
    return state


def validate_engine_lock(expected_identity=None):
    """Require the existing shared engine lock; never create a replacement."""
    for path in (ENGINE_LOCK, *ENGINE_LOCK.parents):
        if path.is_symlink():
            raise RuntimeError("Symbolic-link engine lock path prohibited")
    parent = ENGINE_LOCK.parent.stat()
    if parent.st_uid != 1000 or parent.st_mode & 0o022:
        raise RuntimeError("Unsafe engine lock directory")
    fd = os.open(ENGINE_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError("Invalid engine lock file identity")
        if info.st_uid != 1000 or info.st_gid != 1000:
            raise RuntimeError("Invalid engine lock ownership")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("Invalid engine lock permissions")
        identity = info.st_dev, info.st_ino
        current = ENGINE_LOCK.lstat()
        if (current.st_dev, current.st_ino) != identity:
            raise RuntimeError("Engine lock identity changed during validation")
        if expected_identity is not None and identity != expected_identity:
            raise RuntimeError("Engine lock identity changed")
        return identity
    finally:
        os.close(fd)


def _validate_subprocess_identity(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validate exact clone identity, engine and command."""

    validate_lock_lease(lease, lock_path)
    config = require_config(config)
    if config.lock != lease.path:
        raise RuntimeError("Rehearsal lock mismatch")

    if (
        os.getuid() != 1000
        or os.geteuid() != 1000
        or os.getgid() != 1000
        or os.getegid() != 1000
    ):
        raise RuntimeError("Incorrect execution account")

    registered = validate_registered_stage8(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )
    weather, checkpoints = config.weather, config.checkpoints
    engine_lock_identity = validate_engine_lock()

    engine_info = ENGINE.lstat()

    if not stat.S_ISREG(engine_info.st_mode):
        raise RuntimeError("Invalid recovery engine")

    if engine_info.st_uid != 0 or engine_info.st_gid != 0:
        raise RuntimeError("Recovery engine ownership invalid")

    if stat.S_IMODE(engine_info.st_mode) & 0o022:
        raise RuntimeError("Recovery engine permissions invalid")

    actual_hash = hashlib.sha256(
        ENGINE.read_bytes()
    ).hexdigest()

    if actual_hash != EXPECTED_HASH:
        raise RuntimeError("Recovery engine fingerprint mismatch")

    command = [
        sys.executable,
        str(ENGINE),
        "--db", str(weather),
        "--start", str(APPROVED_HOUR),
        "--end", str(APPROVED_HOUR + 3540),
        "--only", APPROVED_SENSOR,
        "--commit",
        "--delay", "2",
    ]

    validate_registered_stage8(
        lease, lock_path, config,
        expected_starting_batch=registered["starting_batch"],
    )

    return {
        "command": command,
        "weather": str(weather),
        "checkpoints": str(checkpoints),
        "engine_lock_identity": engine_lock_identity,
        "starting_batch": registered["starting_batch"],
        "execution_enabled": False,
        "mode": "STAGE8_SUBPROCESS_PREPARATION_ONLY",
    }


def execute_guarded_mock(
    lease, lock_path, runner=None, config=None, *, expected_starting_batch=None,
):
    """Exercise guarded handoff without launching a subprocess."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Real execution prohibited")

    if not callable(runner):
        raise ValueError("Explicit mocked runner required")

    prepared = prepare_subprocess(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )
    command = prepared["command"]

    validate_lock_lease(lease, lock_path)
    validate_registered_stage8(
        lease, lock_path, config,
        expected_starting_batch=prepared["starting_batch"],
    )

    from sqlite_v3_recovery_stage8_registered import record_launch_intent
    record_launch_intent(config, lease, prepared["starting_batch"])
    validate_registered_stage8(
        lease, lock_path, config, expected_starting_batch=prepared["starting_batch"],
    )
    outcome = runner(command)

    validate_lock_lease(lease, lock_path)

    if not isinstance(outcome, dict):
        raise ValueError("Invalid runner result")

    returncode = outcome.get("returncode")

    if type(returncode) is not int:
        raise ValueError("Invalid return code")

    return {
        "status": (
            "VERIFY_REQUIRED"
            if returncode == 0
            else "RECONCILIATION_REQUIRED"
        ),
        "returncode": returncode,
        "execution_enabled": False,
        "mode": "STAGE8_MOCK_ONLY",
    }


def run_guarded_subprocess(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Guarded Stage 8 clone recovery, disabled by default."""

    import subprocess

    from sqlite_v3_recovery_stage8_service_authorisation import (
        check_service_authorisation,
    )
    from sqlite_v3_recovery_stage7_guarded_execution import (
        protected_environment,
    )

    if not EXECUTION_ENABLED:
        raise RuntimeError("Real Stage 8 execution disabled")

    validate_lock_lease(lease, lock_path)

    config = require_config(config)
    check_service_authorisation(config)
    from sqlite_v3_recovery_stage8_lifecycle import require_claim

    with config.connect("checkpoints") as db:
        require_claim(db, config, expected_starting_batch=expected_starting_batch)

    prepared = prepare_subprocess_for_execution(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )

    command = prepared["command"]
    env = protected_environment()

    log_path = config.base / "stage8-recovery-execution.log"

    fd = os.open(
        log_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(fd, "wb") as log:
        validate_engine_lock(prepared["engine_lock_identity"])
        validate_registered_stage8(
            lease, lock_path, config,
            expected_starting_batch=prepared["starting_batch"],
        )
        from sqlite_v3_recovery_stage8_registered import record_launch_intent
        record_launch_intent(config, lease, prepared["starting_batch"])
        validate_engine_lock(prepared["engine_lock_identity"])
        validate_registered_stage8(
            lease, lock_path, config, expected_starting_batch=prepared["starting_batch"],
        )
        try:
            process = subprocess.Popen(
                command,
                cwd=str(ENGINE.parent),
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            validate_lock_lease(lease, lock_path)
            return {
                "status": "RECONCILIATION_REQUIRED",
                "returncode": None,
                "timed_out": False,
                "launch_error": str(exc),
            }

        try:
            try:
                returncode = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                return {
                    "status": "RECONCILIATION_REQUIRED",
                    "returncode": None,
                    "timed_out": True,
                }

            return {
                "status": (
                    "VERIFY_REQUIRED"
                    if returncode == 0
                    else "RECONCILIATION_REQUIRED"
                ),
                "returncode": returncode,
                "timed_out": False,
            }

        finally:
            try:
                cleanup_process_group(process)
            finally:
                try:
                    validate_engine_lock(prepared["engine_lock_identity"])
                finally:
                    validate_lock_lease(lease, lock_path)


def prepare_subprocess(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validation-only subprocess preparation."""

    if EXECUTION_ENABLED:
        raise RuntimeError("Stage 8 execution prohibited")

    return _validate_subprocess_identity(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )


def prepare_subprocess_for_execution(
    lease, lock_path, config=None, *, expected_starting_batch=None,
):
    """Validate identity for an explicitly enabled execution."""

    if not EXECUTION_ENABLED:
        raise RuntimeError("Real Stage 8 execution disabled")

    return _validate_subprocess_identity(
        lease, lock_path, config, expected_starting_batch=expected_starting_batch,
    )


def cleanup_process_group(process):
    """Terminate the subprocess group and reap its direct child."""

    import os
    import signal

    if not isinstance(process.pid, int) or process.pid <= 0:
        raise RuntimeError("Invalid subprocess PID")

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # The process group has already disappeared.
        pass

    # Reap the direct child even if it exited earlier.
    process.wait()

    return True
