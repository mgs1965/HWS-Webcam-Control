CREATE TABLE IF NOT EXISTS recovery_attempt_missing_snapshot (
    attempt_id INTEGER NOT NULL
        REFERENCES recovery_attempt(id),

    sensor_id INTEGER NOT NULL,

    timestamp_utc INTEGER NOT NULL,

    starting_collector_batch_id INTEGER NOT NULL
        CHECK(starting_collector_batch_id >= 0),

    PRIMARY KEY(attempt_id, sensor_id, timestamp_utc)
);

CREATE INDEX IF NOT EXISTS idx_recovery_snapshot_attempt
ON recovery_attempt_missing_snapshot(attempt_id);
