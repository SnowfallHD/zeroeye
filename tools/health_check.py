#!/usr/bin/env python3
"""
Health check tool with configurable retry/backoff support.

Features:
- HTTP GET health checks
- TCP port health checks
- Configurable retries with backoff (fixed, exponential, linear)
- Non-transient HTTP errors (4xx/5xx) return CRITICAL immediately
- Backward compatible: default retries=0 preserves original behaviour
"""

import argparse
import socket
import sys
import time
import random
from typing import Tuple, Optional

# Try to import requests; if not available, fall back to urllib
# This keeps the script usable without external dependencies.
try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False
    import urllib.request
    import urllib.error


def get_backoff_delay(attempt: int, base_delay: float, strategy: str) -> float:
    """Compute delay before next retry based on strategy."""
    if strategy == "fixed":
        delay = base_delay
    elif strategy == "exponential":
        delay = base_delay * (2 ** (attempt - 1))
    elif strategy == "linear":
        delay = base_delay * attempt
    else:
        delay = base_delay  # fallback to fixed
    # Add jitter (±20%)
    jitter = random.uniform(-0.2, 0.2) * delay
    return max(0, delay + jitter)


def check_http(url: str,
               timeout: float = 5.0,
               retries: int = 0,
               retry_delay: float = 1.0,
               retry_backoff: str = "fixed") -> Tuple[str, str]:
    """
    Perform HTTP health check with optional retry/backoff.

    Non-transient failures (HTTP 4xx/5xx) are returned immediately
    without retrying. Transient failures (connection errors, timeouts,
    DNS failures) are retried according to parameters.
    """
    last_exception = None

    # Run the check (attempts = retries + 1)
    for attempt in range(1, retries + 2):
        try:
            if HAS_REQUESTS:
                r = requests.get(url, timeout=timeout)
                if r.status_code >= 400:
                    return "CRITICAL", f"HTTP {r.status_code} - {r.reason}"
                return "OK", f"HTTP {r.status_code}"
            else:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = resp.status
                    if status >= 400:
                        return "CRITICAL", f"HTTP {status}"
                    return "OK", f"HTTP {status}"
        except Exception as e:
            last_exception = e
            # Determine if this is a non-transient HTTP error (already handled above)
            # For the exception branch, all are considered transient.
            if attempt < retries + 1:
                delay = get_backoff_delay(attempt, retry_delay, retry_backoff)
                time.sleep(delay)
            else:
                # Last attempt failed
                return "CRITICAL", str(e)

    return "CRITICAL", str(last_exception)


def check_tcp(host: str,
              port: int,
              timeout: float = 5.0,
              retries: int = 0,
              retry_delay: float = 1.0,
              retry_backoff: str = "fixed") -> Tuple[str, str]:
    """
    Perform TCP port health check with optional retry/backoff.

    All socket errors are considered transient and will be retried
    if retries > 0.
    """
    last_exception = None

    for attempt in range(1, retries + 2):
        try:
            s = socket.create_connection((host, port), timeout=timeout)
            s.close()
            return "OK", f"TCP {host}:{port} open"
        except Exception as e:
            last_exception = e
            if attempt < retries + 1:
                delay = get_backoff_delay(attempt, retry_delay, retry_backoff)
                time.sleep(delay)
            else:
                return "CRITICAL", str(e)

    return "CRITICAL", str(last_exception)


def main():
    parser = argparse.ArgumentParser(
        description="Health check tool with configurable retry/backoff"
    )
    parser.add_argument("--url", help="HTTP URL to check (e.g. http://localhost:8080/health)")
    parser.add_argument("--host", help="TCP host to check")
    parser.add_argument("--port", type=int, help="TCP port to check")
    parser.add_argument("--timeout", type=float, default=5.0, help="Connection timeout (seconds)")
    parser.add_argument("--retries", type=int, default=0,
                        help="Number of retries on transient failures (default: 0 = no retry)")
    parser.add_argument("--retry-delay", type=float, default=1.0,
                        help="Base delay between retries in seconds (default: 1.0)")
    parser.add_argument("--retry-backoff", choices=["fixed", "exponential", "linear"],
                        default="fixed",
                        help="Backoff strategy (default: fixed)")
    args = parser.parse_args()

    if args.url:
        status, msg = check_http(args.url, timeout=args.timeout,
                                  retries=args.retries,
                                  retry_delay=args.retry_delay,
                                  retry_backoff=args.retry_backoff)
    elif args.host and args.port:
        status, msg = check_tcp(args.host, args.port, timeout=args.timeout,
                                 retries=args.retries,
                                 retry_delay=args.retry_delay,
                                 retry_backoff=args.retry_backoff)
    else:
        parser.print_help()
        sys.exit(1)

    print(f"{status}: {msg}")
    sys.exit(0 if status == "OK" else 2)


if __name__ == "__main__":
    main()
