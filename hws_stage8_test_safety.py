"""Cooperative Stage 8 test isolation, not an operating-system sandbox.

Use only with trusted tests and disposable fixtures. Native code, deliberately
saved API references and pre-existing file/SQLite objects are not sandboxed.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit


class IsolationViolation(AssertionError):
    """A guarded test attempted an effect outside its fixture."""


_ACTIVE = None
_OPEN_CONTEXT = threading.local()
_OPEN = os.open
_CLOSE = os.close
_READ = os.read
_WRITE = os.write
_LSTAT = os.lstat
_FSTAT = os.fstat
_READLINK = os.readlink
_GETCWD = os.getcwd
_GETUID = os.getuid
_CONNECT = sqlite3.connect
_CLOSE_DATABASE = sqlite3.Connection.close
_SET_AUTHORIZER = sqlite3.Connection.set_authorizer
_PROTECTED = (
    "/mnt/weathercam/data",
    "/mnt/weathercam/meteobridge-analysis",
    "/etc/weathercam",
    "/run/credentials",
)
_SOURCE_SUFFIXES = {".py", ".pyc", ".so", ".sql", ".txt", ".service"}
_CREDENTIAL_ENV = {
    "CREDENTIALS_DIRECTORY", "HWS_METEOBRIDGE_URL",
    "HWS_METEOBRIDGE_USER", "HWS_METEOBRIDGE_PASSWORD",
}


def _within(path, root):
    return path == root or path.startswith(root + "/")


def _canonical(path, *, follow_final=True):
    text = os.fsdecode(path)
    if "\x00" in text:
        raise IsolationViolation("NUL in fixture path")
    if not os.path.isabs(text):
        text = _GETCWD() + "/" + text
    pending = text.split("/")
    parts = []
    links = 0
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            parts = parts[:-1]
            continue
        candidate = "/" + "/".join((*parts, part))
        if any(_within(candidate, protected) for protected in _PROTECTED):
            raise IsolationViolation("Protected installation path prohibited")
        if not pending and not follow_final:
            parts.append(part)
            continue
        try:
            info = _LSTAT(candidate)
        except FileNotFoundError:
            parts.append(part)
            continue
        if stat.S_ISLNK(info.st_mode):
            links += 1
            if links > 40:
                raise IsolationViolation("Too many fixture symbolic links")
            target = _READLINK(candidate)
            if os.path.isabs(target):
                parts = []
            pending = target.split("/") + pending
        else:
            parts.append(part)
    return "/" + "/".join(parts)


def _guarded_open(path, flags, mode=0o777, *, dir_fd=None):
    guard = _ACTIVE
    if guard is None:
        return _OPEN(path, flags, mode, dir_fd=dir_fd)
    writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
    resolved = guard.check_path(path, writing=writing, dir_fd=dir_fd)
    previous = getattr(_OPEN_CONTEXT, "entry", None)
    _OPEN_CONTEXT.entry = (os.fsdecode(path), resolved)
    try:
        return _OPEN(path, flags, mode, dir_fd=dir_fd)
    finally:
        _OPEN_CONTEXT.entry = previous


def _guarded_read(fd, size):
    if _ACTIVE is not None:
        _ACTIVE.check_fd(fd)
    return _READ(fd, size)


def _guarded_write(fd, data):
    if _ACTIVE is not None:
        _ACTIVE.check_fd(fd, writing=True)
    return _WRITE(fd, data)


class _FixtureConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if _ACTIVE is not None:
            try:
                _SET_AUTHORIZER(self, _ACTIVE.authorize_sql)
            except BaseException:
                _CLOSE_DATABASE(self)
                raise
            _ACTIVE.connections.append(self)

    def set_authorizer(self, callback):
        if _ACTIVE is not None:
            _ACTIVE.reject("sqlite.authorizer.replace", "Authorizer replacement prohibited")
        return super().set_authorizer(callback)

    def backup(self, target, *args, **kwargs):
        if _ACTIVE is not None and not any(
            target is connection for connection in _ACTIVE.connections
        ):
            _ACTIVE.reject("sqlite.backup", "Nonfixture backup target prohibited")
        return super().backup(target, *args, **kwargs)


def _guarded_connect(*args, **kwargs):
    if _ACTIVE is None:
        return _CONNECT(*args, **kwargs)
    if len(args) > 5 or "factory" in kwargs:
        _ACTIVE.reject("sqlite.factory", "Custom SQLite factory prohibited")
    return _CONNECT(*args, factory=_FixtureConnection, **kwargs)


def _audit(event, args):
    guard = _ACTIVE
    if guard is None:
        return
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn")) or event in {
        "os.system", "os.fork", "os.forkpty", "os.kill", "os.killpg",
        "os.posix_spawn", "os.posix_spawnp",
    }:
        guard.reject(event, "Network/process operation prohibited")
    if event == "exec" and os.path.basename(args[0].co_filename) == (
        "recover_live_meteobridge_minutes_v2.py"
    ):
        guard.reject(event, "Recovery engine execution prohibited")
    if event == "sqlite3.connect":
        name = os.fsdecode(args[0])
        if name.startswith("file:"):
            uri = urlsplit(name)
            query = parse_qs(uri.query)
            if uri.netloc not in ("", "localhost") or set(query) - {"mode", "cache"}:
                guard.reject(event, "Unsupported SQLite URI")
            if query.get("mode") == ["memory"]:
                guard.reject(event, "File-backed disposable SQLite fixture required")
            name = unquote(uri.path)
        guard.check_path(name, writing=True)
        guard.database_opens.append(name)
    elif event == "sqlite3.connect/handle":
        connection = args[0]
        if not isinstance(connection, _FixtureConnection):
            guard.reject(event, "Unmanaged SQLite connection prohibited")
    elif event in {"sqlite3.enable_load_extension", "sqlite3.load_extension"}:
        guard.reject(event, "SQLite extensions prohibited")
    elif event == "open":
        path, mode, flags = args
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
        entry = getattr(_OPEN_CONTEXT, "entry", None)
        if not isinstance(path, int) and entry is not None and os.fsdecode(path) == entry[0]:
            path = entry[1]
        guard.check_path(path, writing=writing)
    elif event in {"os.remove", "os.rmdir"}:
        guard.check_path(args[0], writing=True, dir_fd=args[1], follow_final=False)
    elif event == "os.mkdir":
        guard.check_path(args[0], writing=True, dir_fd=args[2], follow_final=False)
    elif event in {"os.rename", "os.link"}:
        guard.check_path(args[0], writing=True, dir_fd=args[2])
        guard.check_path(args[1], writing=True, dir_fd=args[3], follow_final=False)
    elif event == "os.symlink":
        destination = guard.check_path(
            args[1], writing=True, dir_fd=args[2], follow_final=False,
        )
        target = os.fsdecode(args[0])
        if not os.path.isabs(target):
            target = os.path.dirname(destination) + "/" + target
        guard.check_path(target, writing=True)
    elif event in {"os.chmod", "os.chown", "os.utime"}:
        guard.check_path(args[0], writing=True, dir_fd=args[-1])
    elif event == "os.truncate":
        guard.check_path(args[0], writing=True)
    elif event in {"os.listdir", "os.scandir"}:
        guard.check_path(args[0])
    elif event == "os.chdir":
        guard.reject(event, "Changing the guarded process working directory prohibited")


sys.addaudithook(_audit)


class FixtureGuard:
    """Own one private fixture tree and guard its trusted test's Python APIs."""

    def __init__(self, *, read_roots=()):
        self.read_roots = tuple(read_roots)
        self.blocked = []
        self.database_opens = []
        self.connections = []
        self.root = None
        self._closed = False

    def reject(self, event, message):
        self.blocked.append(event)
        raise IsolationViolation(f"{message}: {event}")

    def _require_root(self):
        current = _LSTAT(self._root)
        pinned = _FSTAT(self._root_fd)
        if (
            (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino)
            or not stat.S_ISDIR(current.st_mode)
            or current.st_uid != _GETUID()
            or stat.S_IMODE(current.st_mode) != 0o700
        ):
            self.reject("fixture.identity", "Fixture root identity or permissions changed")

    def check_fd(self, fd, *, writing=False):
        info = _FSTAT(fd)
        if writing and self._diagnostics.get(fd) == (info.st_dev, info.st_ino):
            return None
        target = _READLINK(f"/proc/self/fd/{fd}")
        if not target.startswith("/") or target.endswith(" (deleted)"):
            self.reject("filesystem.fd", "Unowned descriptor prohibited")
        return self.check_path(target, writing=writing)

    def check_path(self, path, *, writing=False, dir_fd=None, follow_final=True):
        self._require_root()
        if isinstance(path, int):
            return self.check_fd(path, writing=writing)
        text = os.fsdecode(path)
        if dir_fd not in (None, -1) and not os.path.isabs(text):
            parent = self.check_fd(dir_fd)
            text = parent + "/" + text
        try:
            resolved = _canonical(text, follow_final=follow_final)
        except IsolationViolation:
            self.blocked.append("filesystem.protected")
            raise
        if _within(resolved, self._root):
            return resolved
        if not writing and Path(resolved).suffix in _SOURCE_SUFFIXES and any(
            _within(resolved, allowed) for allowed in self._read_roots
        ):
            return resolved
        if not writing and any(resolved == allowed for allowed in self._read_roots):
            return resolved
        self.reject("filesystem.write" if writing else "filesystem.read", "Nonfixture access prohibited")

    def authorize_sql(self, action, first, second, database, trigger):
        if action == sqlite3.SQLITE_ATTACH or (
            action == sqlite3.SQLITE_FUNCTION and second == "load_extension"
        ):
            self.blocked.append("sqlite.authorizer")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def __enter__(self):
        global _ACTIVE
        if _ACTIVE is not None or self.root is not None or self._closed:
            raise RuntimeError("Nested, overlapping or reused fixture guard prohibited")
        requested = tuple(_canonical(root) for root in self.read_roots)
        if any(
            root in ("/", "/tmp") or any(_within(path, root) for path in _PROTECTED)
            for root in requested
        ):
            raise ValueError("Explicit narrow source read roots required")
        self._read_roots = (*requested, _canonical(Path(os.__file__).parent))
        self._temporary = tempfile.TemporaryDirectory(prefix="hws-stage8-tests-", dir="/tmp")
        self.root = Path(self._temporary.name)
        self._root = str(self.root)
        self._root_fd = None
        self._environment = dict(os.environ)
        self._stack = ExitStack()
        try:
            self._root_fd = _OPEN(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._owner_thread = threading.get_ident()
            self._diagnostics = {
                fd: (_FSTAT(fd).st_dev, _FSTAT(fd).st_ino) for fd in (1, 2)
            }
            self._require_root()
            self._stack.enter_context(patch.object(os, "open", _guarded_open))
            self._stack.enter_context(patch.object(os, "read", _guarded_read))
            self._stack.enter_context(patch.object(os, "write", _guarded_write))
            self._stack.enter_context(patch.object(sqlite3, "connect", _guarded_connect))
            self._stack.enter_context(patch.object(sqlite3.dbapi2, "connect", _guarded_connect))
            self._stack.enter_context(patch.object(sys, "dont_write_bytecode", True))
            self._stack.enter_context(patch.object(tempfile, "tempdir", "/tmp"))
            for name in _CREDENTIAL_ENV:
                os.environ.pop(name, None)
            _ACTIVE = self
            return self
        except BaseException:
            self._stack.close()
            os.environ.clear()
            os.environ.update(self._environment)
            if self._root_fd is not None:
                _CLOSE(self._root_fd)
            self._temporary.cleanup()
            raise

    def close(self):
        global _ACTIVE
        if self._closed:
            return
        if _ACTIVE is not self or threading.get_ident() != self._owner_thread:
            raise RuntimeError("Only the owning test may close its active fixture guard")
        try:
            self._require_root()
            for connection in self.connections:
                _CLOSE_DATABASE(connection)
            self._temporary.cleanup()
        finally:
            _ACTIVE = None
            self._stack.close()
            os.environ.clear()
            os.environ.update(self._environment)
            _CLOSE(self._root_fd)
            self._closed = True

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False
