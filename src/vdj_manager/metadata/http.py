"""Minimal rate-limited JSON HTTP client (stdlib only).

Each external service gets its own :class:`JsonClient` with a requests-per-
second budget. Transient failures (HTTP 429/5xx, connection errors) are
retried with exponential backoff, honouring ``Retry-After`` when present.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)


class RateLimiter:
    """Thread-safe token-bucket rate limiter."""

    def __init__(self, rate: float) -> None:
        """Initialize rate limiter.

        Args:
            rate: Maximum requests per second.
        """
        self._rate = rate
        self._lock = threading.Lock()
        self._last_time = 0.0

    def wait(self) -> None:
        """Block until a request is allowed."""
        with self._lock:
            now = time.monotonic()
            min_interval = 1.0 / self._rate
            earliest = self._last_time + min_interval
            sleep_time = max(0.0, earliest - now)
            # Reserve this time slot while holding the lock
            self._last_time = max(now, earliest)
        # Sleep outside lock so other threads can reserve their slots
        if sleep_time > 0:
            time.sleep(sleep_time)


# Shared per-service limiters: every client of a service in this process
# (including the older online mood/genre lookups) draws from one budget.
MUSICBRAINZ_LIMITER = RateLimiter(rate=1.0)
LASTFM_LIMITER = RateLimiter(rate=4.0)

USER_AGENT = "VDJManager/0.1 (https://github.com/akhilguliani/music-library-manager)"
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class HttpError(Exception):
    """Non-retryable HTTP error (e.g. 400/401/404)."""

    def __init__(self, status: int, body: str = ""):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status


class JsonClient:
    """GET/POST JSON against one service with rate limiting and retries."""

    def __init__(
        self,
        base_url: str,
        rate: float,
        headers: dict[str, str] | None = None,
        max_retries: int = 4,
        timeout: float = 30.0,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        self.max_retries = max_retries
        self.timeout = timeout
        self._limiter = limiter or RateLimiter(rate)

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urllib.parse.urlencode(params, doseq=True)}" if params else ""
        return self._request(urllib.request.Request(f"{self.base_url}{path}{query}"))

    def post_form(self, path: str, data: dict[str, Any]) -> Any:
        body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(f"{self.base_url}{path}", data=body, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        return self._request(req)

    def _request(self, req: urllib.request.Request) -> Any:
        for name, value in self.headers.items():
            req.add_header(name, value)
        for attempt in range(self.max_retries + 1):
            self._limiter.wait()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8") or "null")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace") if e.fp else ""
                if e.code not in _RETRYABLE_STATUS or attempt == self.max_retries:
                    raise HttpError(e.code, body) from e
                hinted = _retry_after(e.headers.get("Retry-After"))
                delay = hinted if hinted is not None else 2.0 * 2**attempt
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt == self.max_retries:
                    raise
                delay = 2.0 * 2**attempt
                logger.debug("Network error on %s: %s", req.full_url, e)
            logger.debug("Retrying %s in %.1fs", req.full_url, delay)
            time.sleep(min(delay, 60.0))
        raise RuntimeError("unreachable")  # pragma: no cover


def _retry_after(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None
