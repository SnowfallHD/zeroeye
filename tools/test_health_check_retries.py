#!/usr/bin/env python3
import unittest

import health_check


class RetryHealthCheckTests(unittest.TestCase):
    def test_success_after_transient_failure(self):
        responses = [
            ("CRITICAL", "Connection refused", 0),
            ("OK", "HTTP 200", 200),
        ]

        def check_once():
            return responses.pop(0)

        status, detail, value, attempts, latency_ms = health_check.run_with_retries(
            check_once,
            retries=2,
            backoff_seconds=0,
        )

        self.assertEqual(status, "OK")
        self.assertEqual(detail, "HTTP 200")
        self.assertEqual(value, 200)
        self.assertEqual(attempts, 2)
        self.assertGreaterEqual(latency_ms, 0)

    def test_exhausted_transient_retries(self):
        attempts_seen = []

        def check_once():
            attempts_seen.append(1)
            return "CRITICAL", "Connection timeout (1s)", 0

        status, detail, value, attempts, latency_ms = health_check.run_with_retries(
            check_once,
            retries=2,
            backoff_seconds=0,
        )

        self.assertEqual(status, "CRITICAL")
        self.assertEqual(detail, "Connection timeout (1s)")
        self.assertEqual(value, 0)
        self.assertEqual(attempts, 3)
        self.assertEqual(len(attempts_seen), 3)
        self.assertGreaterEqual(latency_ms, 0)


if __name__ == "__main__":
    unittest.main()
