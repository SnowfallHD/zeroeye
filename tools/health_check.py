#!/usr/bin/env python3
"""
Health check utility with configurable retry and exponential backoff.

Supports HTTP(S) and TCP health checks. By default, performs a single
attempt and returns CRITICAL on failure. When retry is enabled, transient
errors (connection refused, timeout, DNS failures) are retried with
configurable delay and exponential backoff.

Usage:
    python3 health_check.py --type http --target http://example.com/health
    python3 health_check.py --type tcp --target example.com:443 --retry 3 --delay 1
"""

import argparse
import logging
import socket
import sys
import time
from typing import Optional
from urllib.request import Request, urlopen, URLError
from urllib.error import HTTPError

logger = logging.getLogger(__name__)


class HealthCheckResult:
    """Result of a health check."""
    def __init__(self, ok: bool, status: str = "OK", message: str = ""):
        self.ok = ok
        self.status = status
        self.message = message

    def __str__(self):
        return f"{self.status}: {self.message}"


class HealthCheck:
    """
    Configurable health checker with retry/backoff support.

    Args:
        retry: Number of retry attempts (0 = no retry). Default 0.
        delay: Initial delay in seconds between retries. Default 1.
        backoff: Multiplier for exponential backoff (e.g., 2.0). Default 2.0.
        timeout: Timeout in seconds for each attempt. Default 5.
    """
    def __init__(
        self,
        retry: int = 0,
        delay: float = 1.0,
        backoff: float = 2.0,
        timeout: float = 5.0,
    ):
        self.retry = retry
        self.delay = delay
        self.backoff = backoff
        self.timeout = timeout

    def _is_transient_error(self, error: Exception) -> bool:
        """Determine if an error is transient (connection refused, timeout, DNS)."""
        if isinstance(error, (socket.timeout, TimeoutError)):
            return True
        if isinstance(error, ConnectionRefusedError):
            return True
        if isinstance(error, socket.gaierror):  # DNS failure
            return True
        if isinstance(error, URLError):
            # URLError wraps socket errors (ConnectionRefusedError, timeout, etc.)
            cause = error.reason
            if isinstance(cause, (ConnectionRefusedError, socket.timeout)):
                return True
            # Also treat generic OSError as potentially transient
            if isinstance(cause, OSError):
                return True
        if isinstance(error, HTTPError):
            # 5xx server errors are often transient
            if error.code >= 500:
                return True
        return False

    def check_http(self, url: str) -> HealthCheckResult:
        """
        Perform an HTTP health check with optional retry.

        Returns OK on 2xx status, WARNING on 3xx/4xx, CRITICAL on errors or 5xx.
        """
        attempt = 0
        max_attempts = 1 + max(0, self.retry)
        current_delay = self.delay

        while attempt < max_attempts:
            attempt += 1
            try:
                req = Request(url, method="GET")
                with urlopen(req, timeout=self.timeout) as response:
                    status_code = response.status
                    if 200 <= status_code < 300:
                        return HealthCheckResult(True, "OK", f"HTTP {status_code}")
                    elif status_code < 400:
                        # 3xx redirect – consider warning
                        return HealthCheckResult(False, "WARNING", f"HTTP {status_code} (redirect)")
                    elif status_code < 500:
                        # 4xx client error – non-transient
                        return HealthCheckResult(False, "CRITICAL", f"HTTP {status_code} (client error)")
                    else:
                        # 5xx server error – potentially transient
                        if attempt < max_attempts:
                            logger.warning(f"Attempt {attempt}/{max_attempts}: HTTP {status_code}, retrying...")
                            time.sleep(current_delay)
                            current_delay *= self.backoff
                            continue
                        return HealthCheckResult(False, "CRITICAL", f"HTTP {status_code}")
            except HTTPError as e:
                if e.code >= 500 and attempt < max_attempts:
                    logger.warning(f"Attempt {attempt}/{max_attempts}: HTTP {e.code}, retrying...")
                    time.sleep(current_delay)
                    current_delay *= self.backoff
                    continue
                return HealthCheckResult(False, "CRITICAL", f"HTTP error {e.code}: {e.reason}")
            except (URLError, OSError, socket.error) as e:
                if self._is_transient_error(e) and attempt < max_attempts:
                    logger.warning(f"Attempt {attempt}/{max_attempts}: {e}, retrying...")
                    time.sleep(current_delay)
                    current_delay *= self.backoff
                    continue
                return HealthCheckResult(False, "CRITICAL", f"Connection failed: {e}")
        # Should not reach here
        return HealthCheckResult(False, "CRITICAL", "Max attempts reached")

    def check_tcp(self, host: str, port: int) -> HealthCheckResult:
        """
        Perform a TCP health check (port open) with optional retry.

        Returns OK on successful connection, CRITICAL on failure.
        """
        attempt = 0
        max_attempts = 1 + max(0, self.retry)
        current_delay = self.delay

        while attempt < max_attempts:
            attempt += 1
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self.timeout)
                sock.connect((host, port))
                sock.close()
                return HealthCheckResult(True, "OK", f"Port {port} open")
            except (socket.timeout, ConnectionRefusedError, OSError) as e:
                if self._is_transient_error(e) and attempt < max_attempts:
                    logger.warning(f"Attempt {attempt}/{max_attempts}: {e}, retrying...")
                    time.sleep(current_delay)
                    current_delay *= self.backoff
                    continue
                return HealthCheckResult(False, "CRITICAL", f"TCP connection failed: {e}")
        return HealthCheckResult(False, "CRITICAL", "Max attempts reached")


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Health check tool with retry/backoff support."
    )
    parser.add_argument(
        "--type",
        choices=["http", "tcp"],
        required=True,
        help="Type of health check (http or tcp)",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="For HTTP: full URL (e.g., http://example.com/health). "
             "For TCP: host:port (e.g., example.com:443).",
    )
    parser.add_argument(
        "--retry",
        type=int,
        default=0,
        help="Number of retry attempts before declaring failure (default: 0 = no retry)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Initial delay in seconds between retries (default: 1.0)",
    )
    parser.add_argument(
        "--backoff",
        type=float,
        default=2.0,
        help="Exponential backoff multiplier (default: 2.0)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Timeout in seconds for each attempt (default: 5.0)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args(argv)


def main():
    args = parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    checker = HealthCheck(
        retry=args.retry,
        delay=args.delay,
        backoff=args.backoff,
        timeout=args.timeout,
    )

    if args.type == "http":
        result = checker.check_http(args.target)
    else:
        # TCP: parse host:port
        try:
            host, port_str = args.target.rsplit(":", 1)
            port = int(port_str)
        except ValueError:
            logger.error("Invalid TCP target format. Use host:port (e.g., example.com:443)")
            sys.exit(3)
        result = checker.check_tcp(host, port)

    logger.info(str(result))
    if result.ok:
        sys.exit(0)
    elif result.status == "WARNING":
        sys.exit(1)
    else:
        sys.exit(2)  # CRITICAL


if __name__ == "__main__":
    main()
