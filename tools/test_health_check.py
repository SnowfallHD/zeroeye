#!/usr/bin/env python3
"""Tests for the retry/backoff behaviour added to ``health_check.py``.

These tests use only the Python standard library (``unittest``) so they can run
in any environment that can run ``health_check.py`` itself, with no third-party
dependencies.

Run with:
    python3 -m unittest test_health_check         # from the tools/ directory
    python3 tools/test_health_check.py             # from the repo root
"""

import os
import socket
import ssl
import sys
import unittest
from unittest import mock

# Allow ``import health_check`` whether the tests are launched from the repo
# root or from the tools/ directory.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import health_check  # noqa: E402


class _FlakyCheck:
    """A fake check function that fails transiently a fixed number of times.

    It mimics the 5-tuple contract of ``check_http_service`` /
    ``check_tcp_port``: ``(status, detail, code, transient, latency_ms)``.
    """

    def __init__(self, fail_times, transient=True, final_status="OK"):
        self.fail_times = fail_times
        self.transient = transient
        self.final_status = final_status
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            return ("CRITICAL", "Connection refused", 0, self.transient, 1.0)
        if self.final_status == "OK":
            return ("OK", "HTTP 200", 200, False, 12.5)
        return ("CRITICAL", "Connection refused", 0, self.transient, 1.0)


class RunCheckWithRetriesTests(unittest.TestCase):
    def setUp(self):
        # Never actually sleep during tests, but record the requested delays so
        # we can assert the backoff schedule.
        patcher = mock.patch.object(health_check.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_success_after_one_retry(self):
        check = _FlakyCheck(fail_times=1)
        status, detail, code, transient, latency, attempts = health_check.run_check_with_retries(
            check, retry_count=3, backoff_interval=0
        )
        self.assertEqual(status, "OK")
        self.assertEqual(attempts, 1)
        self.assertEqual(check.calls, 2)  # initial + 1 retry
        self.assertEqual(latency, 12.5)

    def test_success_after_multiple_retries(self):
        check = _FlakyCheck(fail_times=2)
        status, _d, _c, _t, _l, attempts = health_check.run_check_with_retries(
            check, retry_count=5, backoff_interval=0
        )
        self.assertEqual(status, "OK")
        self.assertEqual(attempts, 2)
        self.assertEqual(check.calls, 3)

    def test_critical_after_exhausting_retries(self):
        check = _FlakyCheck(fail_times=99, final_status="CRITICAL")
        status, _d, _c, _t, _l, attempts = health_check.run_check_with_retries(
            check, retry_count=3, backoff_interval=0
        )
        self.assertEqual(status, "CRITICAL")
        self.assertEqual(attempts, 3)
        self.assertEqual(check.calls, 4)  # initial + 3 retries

    def test_non_transient_failure_is_not_retried(self):
        check = _FlakyCheck(fail_times=99, transient=False, final_status="CRITICAL")
        status, _d, _c, _t, _l, attempts = health_check.run_check_with_retries(
            check, retry_count=5, backoff_interval=0
        )
        self.assertEqual(status, "CRITICAL")
        self.assertEqual(attempts, 0)
        self.assertEqual(check.calls, 1)  # failed fast, no retries

    def test_zero_retry_count_disables_retries(self):
        check = _FlakyCheck(fail_times=1, final_status="CRITICAL")
        status, _d, _c, _t, _l, attempts = health_check.run_check_with_retries(
            check, retry_count=0, backoff_interval=0
        )
        self.assertEqual(status, "CRITICAL")
        self.assertEqual(attempts, 0)
        self.assertEqual(check.calls, 1)

    def test_exponential_backoff_schedule(self):
        check = _FlakyCheck(fail_times=99, final_status="CRITICAL")
        health_check.run_check_with_retries(check, retry_count=3, backoff_interval=0.5)
        # Delays before retries 1, 2, 3 are 0.5 * 2**0, 2**1, 2**2.
        self.assertEqual(
            [c.args[0] for c in self.sleep.call_args_list],
            [0.5, 1.0, 2.0],
        )

    def test_warning_result_is_not_retried(self):
        def warn():
            return ("WARNING", "HTTP 404", 404, False, 3.0)

        status, _d, _c, _t, _l, attempts = health_check.run_check_with_retries(
            warn, retry_count=5, backoff_interval=0
        )
        self.assertEqual(status, "WARNING")
        self.assertEqual(attempts, 0)


class TransientClassificationTests(unittest.TestCase):
    def test_timeouts_and_refused_are_transient(self):
        for exc in (
            socket.timeout(),
            TimeoutError(),
            ConnectionRefusedError(),
            ConnectionResetError(),
            ConnectionAbortedError(),
            OSError("network is unreachable"),
        ):
            self.assertTrue(
                health_check._is_transient_exception(exc),
                f"{type(exc).__name__} should be transient",
            )

    def test_dns_and_tls_errors_are_not_transient(self):
        for exc in (socket.gaierror("name resolution failed"), ssl.SSLError("bad cert")):
            self.assertFalse(
                health_check._is_transient_exception(exc),
                f"{type(exc).__name__} should not be transient",
            )

    def test_http_5xx_is_transient_4xx_is_not(self):
        # Exercise the status-code based transience path in check_http_service by
        # mocking the underlying HTTP connection.
        for code, expect_transient in [(503, True), (500, True), (404, False)]:
            with mock.patch("http.client.HTTPConnection") as conn_cls:
                conn = conn_cls.return_value
                resp = conn.getresponse.return_value
                resp.status = code
                resp.read.return_value = b"body"
                status, _detail, returned_code, transient, _latency = health_check.check_http_service(
                    "localhost", 8080, "/health", 1
                )
                self.assertEqual(returned_code, code)
                if code >= 500:
                    self.assertEqual(status, "CRITICAL")
                    self.assertEqual(transient, expect_transient)
                else:
                    self.assertEqual(status, "WARNING")
                    self.assertFalse(transient)


class IntegrationTests(unittest.TestCase):
    """End-to-end tests of run_health_checks for a single service/infra check."""

    def setUp(self):
        patcher = mock.patch.object(health_check.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_service_passes_after_retries_and_reports_metadata(self):
        attempts_seq = [
            ("CRITICAL", "Connection refused", 0, True, 1.0),
            ("CRITICAL", "Connection refused", 0, True, 1.0),
            ("OK", "HTTP 200", 200, False, 9.0),
        ]
        with mock.patch.object(health_check, "check_http_service", side_effect=attempts_seq):
            results = health_check.run_health_checks(
                service="backend", retry_count=3, backoff_interval=0
            )
        svc = results["services"]["backend"]
        self.assertEqual(svc["status"], "OK")
        self.assertEqual(svc["retry_attempts"], 2)
        self.assertEqual(svc["final_latency_ms"], 9.0)
        self.assertIn("after 2 retries", svc["detail"])
        self.assertEqual(results["overall_status"], "OK")

    def test_service_fails_after_exhausting_retries(self):
        crit = ("CRITICAL", "Connection refused", 0, True, 1.0)
        with mock.patch.object(
            health_check, "check_http_service", side_effect=[crit] * 10
        ):
            results = health_check.run_health_checks(
                service="backend", retry_count=2, backoff_interval=0
            )
        svc = results["services"]["backend"]
        self.assertEqual(svc["status"], "CRITICAL")
        self.assertEqual(svc["retry_attempts"], 2)
        self.assertEqual(results["overall_status"], "DEGRADED")

    def test_infrastructure_passes_after_retry(self):
        seq = [
            ("CRITICAL", "Connection refused", 0, True, 1.0),
            ("OK", "Connected (2.0ms)", 0, False, 2.0),
        ]
        with mock.patch.object(health_check, "check_tcp_port", side_effect=seq):
            results = health_check.run_health_checks(
                service="redis", retry_count=2, backoff_interval=0
            )
        infra = results["infrastructure"]["redis"]
        self.assertEqual(infra["status"], "OK")
        self.assertEqual(infra["retry_attempts"], 1)
        self.assertEqual(infra["final_latency_ms"], 2.0)

    def test_non_transient_service_failure_is_not_retried(self):
        # gaierror-style non-transient failure -> single attempt, no retries.
        crit = ("CRITICAL", "Name or service not known", 0, False, 1.0)
        check = mock.Mock(side_effect=[crit])
        with mock.patch.object(health_check, "check_http_service", check):
            results = health_check.run_health_checks(
                service="backend", retry_count=5, backoff_interval=0
            )
        svc = results["services"]["backend"]
        self.assertEqual(svc["status"], "CRITICAL")
        self.assertEqual(svc["retry_attempts"], 0)
        self.assertEqual(check.call_count, 1)

    def test_text_detail_unchanged_when_no_retries(self):
        ok = ("OK", "HTTP 200", 200, False, 5.0)
        with mock.patch.object(health_check, "check_http_service", side_effect=[ok]):
            results = health_check.run_health_checks(
                service="backend", retry_count=3, backoff_interval=0
            )
        # No retry suffix should be appended on the happy path.
        self.assertEqual(results["services"]["backend"]["detail"], "HTTP 200")


if __name__ == "__main__":
    unittest.main()
