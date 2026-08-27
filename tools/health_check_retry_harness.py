#!/usr/bin/env python3
"""Local retry/backoff validation harness for tools/health_check.py."""

import socket
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import health_check  # noqa: E402


class _FakeSocket:
    def close(self):
        pass


def test_tcp_success_after_retry():
    attempts = {"count": 0}

    def fake_connect(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ConnectionRefusedError("not ready")
        return _FakeSocket()

    with mock.patch("socket.create_connection", side_effect=fake_connect):
        status, detail, latency, used_attempts = health_check.check_tcp_port(
            "localhost", 1234, timeout=1, retries=2, backoff_seconds=0, sleep_func=lambda _: None
        )

    assert status == "OK"
    assert "Connected" in detail
    assert used_attempts == 2
    assert latency >= 0


def test_tcp_exhausted_retries():
    with mock.patch("socket.create_connection", side_effect=socket.timeout()):
        status, detail, latency, used_attempts = health_check.check_tcp_port(
            "localhost", 1234, timeout=1, retries=2, backoff_seconds=0, sleep_func=lambda _: None
        )

    assert status == "CRITICAL"
    assert "timeout" in detail.lower()
    assert used_attempts == 3
    assert latency >= 0


class _FakeHttpResponse:
    def __init__(self, status, body=b""):
        self.status = status
        self._body = body

    def read(self):
        return self._body


class _FakeHttpConnection:
    responses = []

    def __init__(self, *args, **kwargs):
        pass

    def request(self, *args, **kwargs):
        pass

    def getresponse(self):
        return self.responses.pop(0)

    def close(self):
        pass


def test_http_success_after_5xx_retry():
    _FakeHttpConnection.responses = [
        _FakeHttpResponse(503, b"warming"),
        _FakeHttpResponse(200, b"ok"),
    ]

    with mock.patch("http.client.HTTPConnection", _FakeHttpConnection):
        status, detail, code, used_attempts, latency = health_check.check_http_service(
            "localhost", 8080, "/health", timeout=1, retries=2, backoff_seconds=0, sleep_func=lambda _: None
        )

    assert status == "OK"
    assert detail == "HTTP 200"
    assert code == 200
    assert used_attempts == 2
    assert latency >= 0


def test_run_health_checks_json_retry_metadata():
    def fake_http(*args, **kwargs):
        return "OK", "HTTP 200", 200, 2, 12.3

    def fake_tcp(*args, **kwargs):
        return "OK", "Connected (5.0ms)", 5.0, 2

    with mock.patch.object(health_check, "check_http_service", side_effect=fake_http), \
         mock.patch.object(health_check, "check_tcp_port", side_effect=fake_tcp), \
         mock.patch.object(health_check, "check_disk_usage", return_value=("OK", "disk ok", 1.0)), \
         mock.patch.object(health_check, "check_memory_usage", return_value=("OK", "mem ok", 1.0)), \
         mock.patch.object(health_check, "check_load_average", return_value=("OK", "load ok", 0.1)):
        results = health_check.run_health_checks(json_output=True, retries=2, retry_backoff=0)

    first_service = next(iter(results["services"].values()))
    first_infra = next(iter(results["infrastructure"].values()))
    assert first_service["attempts"] == 2
    assert first_service["latency_ms"] == 12.3
    assert first_infra["attempts"] == 2
    assert first_infra["latency_ms"] == 5.0


if __name__ == "__main__":
    test_tcp_success_after_retry()
    test_tcp_exhausted_retries()
    test_http_success_after_5xx_retry()
    test_run_health_checks_json_retry_metadata()
    print("health check retry harness passed")
