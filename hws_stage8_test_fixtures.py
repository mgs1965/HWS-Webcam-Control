"""Fixture-only bootstrap and identity views; production policy stays unchanged."""

import ast
import builtins
import importlib
import os
from pathlib import Path
import sys
import unittest
from contextlib import ExitStack, contextmanager
from types import ModuleType
from unittest.mock import patch

from hws_stage8_test_safety import (
    FixtureGuard, IsolationViolation, _FSTAT, _GETUID, _LSTAT, _PROTECTED, _READLINK,
    _canonical, _within,
)


_STAT = os.stat
_IMPORT = builtins.__import__
_OS_MODULES = (
    "sqlite_v3_recovery_prepare_stage8_clone",
    "sqlite_v3_recovery_stage7_lock",
    "sqlite_v3_recovery_stage7_guarded_execution",
    "sqlite_v3_recovery_stage8_subprocess",
    "sqlite_v3_recovery_stage8_guarded_handoff",
)


@contextmanager
def engine_constants(source):
    name = "recover_live_meteobridge_minutes_v2"
    if name in sys.modules:
        raise IsolationViolation("Recovery engine module must not be preloaded")
    tree = ast.parse((source / (name + ".py")).read_text())

    def definition(key):
        values = [
            node.value for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == key for target in node.targets)
        ]
        if len(values) != 1:
            raise IsolationViolation("Ambiguous recovery engine constant: " + key)
        return values[0]

    def literal(node):
        if isinstance(node, ast.List):
            return [literal(item) for item in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(literal(item) for item in node.elts)
        if isinstance(node, ast.Name) and node.id == "MPH_PER_MS":
            value = ast.literal_eval(definition(node.id))
            if type(value) not in (int, float):
                raise IsolationViolation("Invalid engine conversion constant")
            return value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            left, right = literal(node.left), literal(node.right)
            if type(left) not in (int, float) or type(right) not in (int, float):
                raise IsolationViolation("Nonnumeric engine constant multiplication")
            return left * right
        return ast.literal_eval(node)

    view = ModuleType(name, "Test-only AST constants; no engine code executed.")
    for key in ("SENSORS", "MAX_HISTORY_SECONDS", "MAX_WINDOW_SECONDS"):
        result = literal(definition(key))
        if key != "SENSORS" and (type(result) is not int or result <= 0):
            raise IsolationViolation("Invalid recovery engine time limit")
        setattr(view, key, result)
    sys.modules[name] = view
    try:
        yield view
    finally:
        del sys.modules[name]


class _FixtureOS:
    def __init__(self, identities):
        self.identities = identities

    def __getattr__(self, name):
        if name in ("getuid", "geteuid", "getgid", "getegid"):
            self.identities.guard._require_root()
            return lambda: 1000
        if name == "fstat":
            return self.fstat
        return getattr(os, name)

    def fstat(self, fd):
        path = _READLINK(f"/proc/self/fd/{fd}")
        if path.endswith(" (deleted)"):
            path = path[:-len(" (deleted)")]
        if not _within(path, str(self.identities.guard.root)):
            raise IsolationViolation("Nonfixture descriptor metadata prohibited")
        info = os.fstat(fd)
        return self.identities.map_info(path, info, _FSTAT(fd))


class FixtureIdentities:
    """Map verified owned fixtures only; preserve explicit negative observations."""

    def __init__(self, guard):
        self.guard = guard
        self.uid = _GETUID()
        self.gid = _LSTAT(guard.root).st_gid
        self.root_artifacts = set()
        self.os = _FixtureOS(self)
        self.metadata = guard.root / "comparison-fixtures"

    def metadata_path(self, path):
        text = os.fsdecode(path)
        if os.path.isabs(text) and any(_within(text, root) for root in _PROTECTED):
            return self.metadata / "protected-paths" / text.lstrip("/")
        return path

    def map_info(self, path, info, actual):
        canonical = _canonical(path)
        if not _within(canonical, str(self.guard.root)):
            return info
        self.guard._require_root()
        if (actual.st_uid, actual.st_gid) != (self.uid, self.gid):
            raise IsolationViolation("Identity mapping requires actual fixture ownership")
        if (info.st_uid, info.st_gid) != (actual.st_uid, actual.st_gid):
            return info
        values = list(info)
        values[4:6] = (0, 0) if Path(canonical) in self.root_artifacts else (1000, 1000)
        extra = {
            name: getattr(info, name) for name in dir(info)
            if name.startswith("st_") and name not in ("st_uid", "st_gid")
        }
        return os.stat_result(values, extra)

    def lstat(self, path):
        target = self.metadata_path(path)
        info = _LSTAT(target)
        return self.map_info(target, info, info)

    def stat(self, path, *, follow_symlinks=True):
        target = self.metadata_path(path)
        info = _STAT(target, follow_symlinks=follow_symlinks)
        return self.map_info(target, info, info)

    def import_module(self, name, globals=None, locals=None, fromlist=(), level=0):
        if name == "os" and globals is not None and globals.get("__name__") in _OS_MODULES:
            return self.os
        return _IMPORT(name, globals, locals, fromlist, level)

    def install(self, stack):
        self.metadata.mkdir(mode=0o700)
        production = self.metadata / "production"
        production.mkdir(mode=0o700)
        for name in ("weather.db", "checkpoints.db"):
            (production / name).write_bytes(b"Disposable identity sentinel; not a database.\n")
        preserved = tuple(
            self.metadata / name for name in (
                "hws-stage8-production-clone-20261207T162932Z",
                "hws-stage8-production-clone-20261208T084117Z",
            )
        )
        for path in preserved:
            path.mkdir(mode=0o700)
        for module in tuple(sys.modules.values()):
            if module is None or not getattr(module, "__name__", "").startswith("sqlite_v3_recovery_"):
                continue
            for name, value in (
                ("PRODUCTION_WEATHER", production / "weather.db"),
                ("PRODUCTION_CHECKPOINTS", production / "checkpoints.db"),
                ("PRESERVED_BASES", preserved),
            ):
                if hasattr(module, name):
                    stack.enter_context(patch.object(module, name, value))
            for name in ("EXECUTION_ENABLED", "FINALISATION_ENABLED", "TRANSITION_ENABLED"):
                if hasattr(module, name):
                    value = getattr(module, name)
                    if value is not False:
                        raise IsolationViolation("Runtime execution flag was already enabled")
                    stack.enter_context(patch.object(module, name, value))
        for name in _OS_MODULES:
            module = sys.modules.get(name)
            if module is not None and hasattr(module, "os"):
                stack.enter_context(patch.object(module, "os", self.os))
        # A few guarded functions import os locally rather than at module scope.
        stack.enter_context(patch.object(builtins, "__import__", self.import_module))
        identities = self

        def lstat(path):
            return identities.lstat(path)

        def stat(path, *, follow_symlinks=True):
            return identities.stat(path, follow_symlinks=follow_symlinks)

        stack.enter_context(patch.object(Path, "lstat", lstat))
        stack.enter_context(patch.object(Path, "stat", stat))


class GuardedStage8TestCase(unittest.TestCase):
    MODULES = {}

    def setUp(self):
        source = Path(__file__).parent
        self.guard = self.enterContext(FixtureGuard(read_roots=(source,)))
        self.stack = self.enterContext(ExitStack())
        self.engine_constants = self.stack.enter_context(engine_constants(source))
        scope = sys.modules[type(self).__module__]
        self.stack.enter_context(patch.object(scope, "ROOT", self.guard.root, create=True))
        modules = {}
        for alias, name in self.MODULES.items():
            modules[alias] = importlib.import_module(name)
            self.stack.enter_context(patch.object(scope, alias, modules[alias], create=True))
        for name in (
            "sqlite_v3_recovery_stage7_lock",
            "sqlite_v3_recovery_stage7_reconcile_coordinator",
        ):
            importlib.import_module(name)
        self.identities = FixtureIdentities(self.guard)
        self.identities.install(self.stack)
