"""
Rate Limiter (LLM10 / AG05)

Simple in-process sliding-window rate limiter.  Limits:
- /api/analyze  – expensive LLM-heavy endpoint:  5 req / min per IP
- All other API endpoints:                        60 req / min per IP

Uses a deque-based sliding window so no external dependency is required.
In production with multiple workers, replace this with Redis-backed throttling.
"""

import time
import logging
import ipaddress
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger("trace.security.rate_limiter")

# (window_seconds, max_requests)
_ROUTE_LIMITS: Dict[str, Tuple[int, int]] = {
    "/api/analyze": (60, 5),   # 5 uploads per minute per IP
}
_DEFAULT_LIMIT: Tuple[int, int] = (60, 120)   # 120 req / min per IP


class _SlidingWindow:
    """Thread-compatible (single-process) sliding window counter."""

    __slots__ = ("window", "max_req", "_timestamps")

    def __init__(self, window_seconds: int, max_requests: int) -> None:
        self.window   = window_seconds
        self.max_req  = max_requests
        self._timestamps: Deque[float] = deque()

    def is_allowed(self) -> bool:
        """Evict timestamps outside the window, then allow the request if it's still under max_req."""
        now = time.monotonic()
        cutoff = now - self.window

        # Evict expired timestamps
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()

        if len(self._timestamps) >= self.max_req:
            return False

        self._timestamps.append(now)
        return True

    def retry_after(self) -> int:
        """Seconds until the oldest request expires from the window."""
        if not self._timestamps:
            return 0
        elapsed = time.monotonic() - self._timestamps[0]
        return max(1, int(self.window - elapsed))


class RateLimiter(BaseHTTPMiddleware):
    """
    Starlette middleware that enforces per-IP sliding-window rate limits.
    """

    def __init__(self, app, trusted_proxy_hops: int = 0, **kwargs):
        super().__init__(app, **kwargs)
        self._trusted_proxy_hops = max(0, trusted_proxy_hops)
        # ip -> route_key -> _SlidingWindow
        self._windows: Dict[str, Dict[str, _SlidingWindow]] = defaultdict(dict)

    def _get_client_ip(self, request: Request) -> str:
        """Extract the client IP relative to the configured trusted proxy chain."""
        xff = request.headers.get("x-forwarded-for")
        if xff and self._trusted_proxy_hops > 0:
            addresses = [address.strip() for address in xff.split(",")]
            client_index = len(addresses) - self._trusted_proxy_hops - 1
            if client_index >= 0:
                candidate = addresses[client_index]
                try:
                    return str(ipaddress.ip_address(candidate))
                except ValueError:
                    logger.warning("Ignoring malformed client address in X-Forwarded-For.")
        return request.client.host if request.client else "unknown"

    def _get_window(self, ip: str, route_key: str) -> _SlidingWindow:
        """Get (or lazily create) the sliding-window counter for this IP + route."""
        if route_key not in self._windows[ip]:
            window_s, max_req = _ROUTE_LIMITS.get(route_key, _DEFAULT_LIMIT)
            self._windows[ip][route_key] = _SlidingWindow(window_s, max_req)
        return self._windows[ip][route_key]

    async def dispatch(self, request: Request, call_next):
        """Starlette middleware hook: rate-limit /api and /ws requests per-IP, returning HTTP 429 if the limit is exceeded."""
        # Only rate-limit API routes
        path = request.url.path
        if not path.startswith("/api/") and not path.startswith("/ws/"):
            return await call_next(request)

        ip = self._get_client_ip(request)
        # Use exact path for configured routes, else the default bucket
        route_key = path if path in _ROUTE_LIMITS else "_default"
        window = self._get_window(ip, route_key)

        if not window.is_allowed():
            retry = window.retry_after()
            logger.warning("Rate limit exceeded for IP %s on %s. Retry after %ds.", ip, path, retry)
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Too many requests. Please slow down.",
                    "retry_after_seconds": retry,
                },
                headers={"Retry-After": str(retry)},
            )

        return await call_next(request)
