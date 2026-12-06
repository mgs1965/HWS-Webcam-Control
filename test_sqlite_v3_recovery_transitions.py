#!/usr/bin/env python3
"""Stage 3C transition validation."""

import unittest
from datetime import datetime, timezone, timedelta

from sqlite_v3_recovery_transitions import decide


NOW = datetime(
    2026, 12, 5, 17, 30,
    tzinfo=timezone.utc
)


class TransitionTests(unittest.TestCase):

    def test_complete(self):
        result = decide(21, 0, 1, 21, NOW)

        self.assertEqual(result.status, "COMPLETE")
        self.assertEqual(result.inserted, 21)
        self.assertEqual(result.remaining, 0)
        self.assertIsNone(result.retry_at)
        self.assertFalse(result.terminal)

    def test_partial(self):
        result = decide(21, 7, 1, 14, NOW)

        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.inserted, 14)
        self.assertEqual(result.remaining, 7)

        self.assertEqual(
            result.retry_at,
            (NOW + timedelta(minutes=2)).isoformat()
        )

    def test_backoff(self):
        for attempt, minutes in (
            (1, 2),
            (2, 4),
            (3, 8),
            (4, 16),
        ):
            with self.subTest(attempt=attempt):
                result = decide(
                    10, 5, attempt, 5, NOW
                )

                self.assertEqual(
                    result.status, "PARTIAL"
                )

                self.assertEqual(
                    result.retry_at,
                    (
                        NOW + timedelta(minutes=minutes)
                    ).isoformat()
                )

    def test_terminal(self):
        result = decide(10, 5, 5, 5, NOW)

        self.assertEqual(result.status, "FAILED")
        self.assertTrue(result.terminal)
        self.assertIsNone(result.retry_at)

    def test_no_progress(self):
        result = decide(21, 21, 1, 0, NOW)

        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.inserted, 0)

    def test_audit_mismatch(self):
        with self.assertRaises(ValueError):
            decide(21, 7, 1, 13, NOW)

    def test_missing_count_increases(self):
        with self.assertRaises(ValueError):
            decide(7, 8, 1, 0, NOW)

    def test_invalid_attempt(self):
        with self.assertRaises(ValueError):
            decide(10, 5, 6, 5, NOW)


if __name__ == "__main__":
    unittest.main(verbosity=2)
