#!/usr/bin/env python3
"""HWS Stage 3C verified interruption finalisation."""

import argparse
import sqlite3
from pathlib import Path

from sqlite_v3_recovery_batch_correlation import correlate
from sqlite_v3_recovery_finalise import finalise_atomic
from sqlite_v3_recovery_interrupted import (
    WEATHER, CHECKPOINTS, readonly, count_missing
)
from sqlite_v3_recovery_transitions import decide


def verify(checkpoint_id, batch_id):
    with readonly(CHECKPOINTS) as cp, readonly(WEATHER) as weather:
        row = cp.execute("""
            SELECT c.station_id,c.sensor_code,c.hour_utc,
                   c.remaining_missing,c.attempt_count,
                   c.status,a.id,a.starting_batch_id,
                   a.status
            FROM recovery_checkpoint c
            JOIN recovery_attempt a
              ON a.checkpoint_id=c.id
             AND a.attempt_number=c.attempt_count
            WHERE c.id=?
        """, (checkpoint_id,)).fetchone()

        if row is None:
            raise RuntimeError("No matching recovery attempt")

        station, code, hour, before, attempts, status, \
            attempt_id, starting_batch, attempt_status = row

        if status != "RUNNING" or attempt_status != "STARTED":
            raise RuntimeError("Attempt not eligible for reconciliation")

        if batch_id <= starting_batch:
            raise RuntimeError("Batch precedes attempt")

        sensor = weather.execute("""
            SELECT id FROM sensor
            WHERE station_id=? AND code=?
        """, (station, code)).fetchone()

        if sensor is None:
            raise RuntimeError("Sensor mapping missing")

        evidence = correlate(batch_id, station, code, hour)

        after = count_missing(weather, sensor[0], hour)

        decision = decide(
            before=before,
            after=after,
            attempts=attempts,
            audit_inserted=evidence["verified_inserted"],
        )

        return attempt_id, before, after, decision


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=int, required=True)
    parser.add_argument("--batch-id", type=int, required=True)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()

    if args.checkpoint <= 0 or args.batch_id <= 0:
        parser.error("Positive identifiers required")

    attempt_id, before, after, decision = verify(
        args.checkpoint, args.batch_id
    )

    print("===== VERIFIED INTERRUPTION FINALISATION =====")
    print("Checkpoint:", args.checkpoint)
    print("Attempt:", attempt_id)
    print("Batch:", args.batch_id)
    print("Missing before:", before)
    print("Missing after:", after)
    print("Decision:", decision.status)

    if not args.commit:
        print("DRY RUN: No database changes")
        return

    with sqlite3.connect(str(CHECKPOINTS)) as cp:
        cp.execute("PRAGMA foreign_keys=ON")
        cp.execute("BEGIN IMMEDIATE")

        try:
            # Revalidate checkpoint state inside transaction.
            row = cp.execute("""
                SELECT status,remaining_missing
                FROM recovery_checkpoint
                WHERE id=?
            """, (args.checkpoint,)).fetchone()

            if row != ("RUNNING", before):
                raise RuntimeError("Checkpoint changed during verification")

            finalise_atomic(
                cp,
                checkpoint_id=args.checkpoint,
                attempt_id=attempt_id,
                batch_id=args.batch_id,
                before=before,
                after=after,
                audit_inserted=decision.inserted,
            )

            cp.commit()
        except BaseException:
            cp.rollback()
            raise

    print("PASS: Verified checkpoint finalised")


if __name__ == "__main__":
    main()
