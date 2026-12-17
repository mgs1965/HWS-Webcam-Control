"""Receiver-scoped observation storage, independent of production SQLite v3."""

import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

APPLICATION_ID = 0x48575353
SCHEMA_VERSION = 1

SCHEMA = (
    """CREATE TABLE reception (
        id INTEGER PRIMARY KEY,
        station_id INTEGER NOT NULL CHECK(station_id IN (0, 1, 2)),
        receiver_id TEXT NOT NULL,
        event_key TEXT,
        received_utc INTEGER NOT NULL CHECK(received_utc >= 0),
        message_type TEXT NOT NULL,
        payload BLOB NOT NULL,
        UNIQUE(station_id, receiver_id, event_key)
    )""",
    """CREATE TABLE measurement (
        reception_id INTEGER NOT NULL REFERENCES reception(id),
        ordinal INTEGER NOT NULL,
        sensor_key TEXT NOT NULL,
        metric TEXT NOT NULL,
        observed_utc INTEGER CHECK(observed_utc >= 0),
        value REAL,
        unit TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('raw', 'derived', 'archive')),
        interval_seconds INTEGER CHECK(interval_seconds > 0),
        status TEXT NOT NULL CHECK(status IN ('valid', 'invalid', 'unverified')),
        reason TEXT,
        CHECK(status != 'valid' OR value IS NOT NULL),
        CHECK(status = 'valid' OR reason IS NOT NULL),
        CHECK(kind != 'archive' OR interval_seconds IS NOT NULL),
        PRIMARY KEY(reception_id, ordinal)
    ) WITHOUT ROWID""",
    """CREATE INDEX measurement_sensor_time
       ON measurement(sensor_key, metric, observed_utc)""",
)


class StagingError(ValueError):
    """The database or observation cannot safely be used for staging."""


@dataclass(frozen=True)
class Measurement:
    sensor_key: str
    metric: str
    unit: str
    value: float | None
    observed_utc: int | None = None
    kind: Literal['raw', 'derived', 'archive'] = 'raw'
    interval_seconds: int | None = None
    status: Literal['valid', 'invalid', 'unverified'] = 'valid'
    reason: str | None = None

    def __post_init__(self):
        if not all(s.strip() for s in (self.sensor_key, self.metric, self.unit)):
            raise StagingError('Measurement identity and unit are required')
        if self.observed_utc is not None and (
            type(self.observed_utc) is not int or self.observed_utc < 0
        ):
            raise StagingError('Observation time must be UTC epoch seconds')
        if self.value is not None and (
            type(self.value) not in (int, float) or not math.isfinite(self.value)
        ):
            raise StagingError('Measurement value must be finite or absent')
        if self.kind not in ('raw', 'derived', 'archive'):
            raise StagingError('Unknown measurement kind')
        if self.interval_seconds is not None and (
            type(self.interval_seconds) is not int or self.interval_seconds < 1
        ):
            raise StagingError('Interval must be positive whole seconds')
        if self.kind == 'archive' and self.interval_seconds is None:
            raise StagingError('Archive measurements require an interval')
        if self.status not in ('valid', 'invalid', 'unverified'):
            raise StagingError('Unknown measurement status')
        if self.status == 'valid' and self.value is None:
            raise StagingError('A valid measurement requires a value')
        if self.status != 'valid' and not (self.reason and self.reason.strip()):
            raise StagingError('Invalid or unverified measurements require a reason')


@dataclass(frozen=True)
class Reception:
    station_id: int
    receiver_id: str
    received_utc: int
    message_type: str
    payload: bytes
    measurements: tuple[Measurement, ...] = ()
    event_key: str | None = None

    def __post_init__(self):
        if type(self.station_id) is not int or self.station_id not in (0, 1, 2):
            raise StagingError('Station must be 0, 1 or 2')
        if not self.receiver_id.strip() or not self.message_type.strip():
            raise StagingError('Receiver and message type are required')
        if self.event_key is not None and not self.event_key.strip():
            raise StagingError('Event key must be nonempty or absent')
        if type(self.received_utc) is not int or self.received_utc < 0:
            raise StagingError('Reception time must be UTC epoch seconds')
        if not isinstance(self.payload, bytes) or not self.payload:
            raise StagingError('Original payload bytes are required')


class Staging:
    def __init__(self, path: Path, *, timeout: float = 2):
        if not 0 < timeout <= 10:
            raise StagingError('Busy timeout must be greater than 0 and at most 10 seconds')
        self.path = path.resolve()
        self.timeout = timeout

    def _connect(self, mode: str) -> sqlite3.Connection:
        return sqlite3.connect(
            f'{self.path.as_uri()}?mode={mode}', uri=True, timeout=self.timeout
        )

    @staticmethod
    def _identity(db: sqlite3.Connection) -> tuple[int, int]:
        return db.execute(
            'SELECT application_id, user_version FROM pragma_application_id(), pragma_user_version()'
        ).fetchone()

    def initialise(self) -> None:
        with closing(self._connect('rwc')) as db:
            identity = self._identity(db)
            if identity not in ((0, 0), (APPLICATION_ID, SCHEMA_VERSION)):
                raise StagingError('Not a compatible HWS staging database')
            if identity == (0, 0):
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    identity = self._identity(db)
                    if identity == (0, 0) and not db.execute(
                        'SELECT 1 FROM sqlite_schema LIMIT 1'
                    ).fetchone():
                        for statement in SCHEMA:
                            db.execute(statement)
                        db.execute(f'PRAGMA application_id = {APPLICATION_ID}')
                        db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
                    elif identity != (APPLICATION_ID, SCHEMA_VERSION):
                        raise StagingError('Not a compatible HWS staging database')
            if db.execute('PRAGMA journal_mode = WAL').fetchone()[0] != 'wal':
                raise StagingError('HWS staging requires WAL mode')

    def record(self, packet: Reception) -> tuple[int, bool]:
        """Store a packet atomically; return its ID and whether it was new."""
        with closing(self._connect('rw')) as db, db:
            if self._identity(db) != (APPLICATION_ID, SCHEMA_VERSION):
                raise StagingError('Not a compatible HWS staging database')
            db.execute('PRAGMA foreign_keys = ON')
            cursor = db.execute(
                """INSERT INTO reception(station_id, receiver_id, event_key,
                       received_utc, message_type, payload)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(station_id, receiver_id, event_key) DO NOTHING""",
                (packet.station_id, packet.receiver_id, packet.event_key,
                 packet.received_utc, packet.message_type, packet.payload),
            )
            if not cursor.rowcount:
                packet_id, message_type, payload = db.execute(
                    """SELECT id, message_type, payload FROM reception
                       WHERE station_id=? AND receiver_id=? AND event_key=?""",
                    (packet.station_id, packet.receiver_id, packet.event_key),
                ).fetchone()
                if message_type != packet.message_type or payload != packet.payload:
                    raise StagingError('Receiver event key reused with different payload')
                return packet_id, False
            packet_id = cursor.lastrowid
            db.executemany(
                """INSERT INTO measurement(reception_id, ordinal, sensor_key,
                       metric, observed_utc, value, unit, kind, interval_seconds,
                       status, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (packet_id, ordinal, m.sensor_key, m.metric, m.observed_utc,
                     m.value, m.unit, m.kind, m.interval_seconds, m.status, m.reason)
                    for ordinal, m in enumerate(packet.measurements)
                ],
            )
            return packet_id, True

    def observations(self, station_id: int, receiver_id: str, sensor_key: str,
                     metric: str, start_utc: int, end_utc: int) -> list[sqlite3.Row]:
        """Query a half-open source-time range; unstamped polls are not timed observations."""
        with closing(self._connect('ro')) as db:
            if self._identity(db) != (APPLICATION_ID, SCHEMA_VERSION):
                raise StagingError('Not a compatible HWS staging database')
            db.row_factory = sqlite3.Row
            return db.execute(
                """SELECT r.station_id, r.receiver_id, r.event_key, r.received_utc,
                          r.message_type, r.payload, m.*
                   FROM measurement m JOIN reception r ON r.id=m.reception_id
                   WHERE r.station_id=? AND r.receiver_id=? AND m.sensor_key=?
                     AND m.metric=? AND m.observed_utc>=? AND m.observed_utc<?
                   ORDER BY m.observed_utc, m.reception_id, m.ordinal""",
                (station_id, receiver_id, sensor_key, metric, start_utc, end_utc),
            ).fetchall()
