"""Thread-safe, bounded in-process sliding-window rate limiter for FastAPI.

Note: This in-memory limiter is defense-in-depth for single-process or local
deployments and does NOT provide globally consistent counts across multiple
Uvicorn worker processes or separate hosts. Nginx edge rate limiting
(Phase 4G-5) is the primary public deployment control.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import jwt
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from backend.app.config import BackendSettings
from backend.app.middleware.client_ip import resolve_client_ip
from backend.app.services.auth_service import decode_access_token

_UPLOAD_URL_RE = re.compile(r"^/api/v1/projects/\d+/datasets/upload-url$")
_UPLOAD_PUT_RE = re.compile(r"^/api/v1/projects/\d+/datasets/upload/[^/]+$")
_UPLOAD_CONFIRM_RE = re.compile(r"^/api/v1/projects/\d+/datasets/confirm$")
_DATASET_MAPPING_RE = re.compile(
    r"^/api/v1/projects/\d+/datasets/\d+/mapping$"
)
_PROJECT_DELETE_RE = re.compile(r"^/api/v1/projects/\d+$")
_JOB_SUBMIT_RE = re.compile(r"^/api/v1/projects/\d+/jobs$")

_WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_EXEMPT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/health",
        "/api/v1/health/live",
        "/api/v1/health/ready",
        "/docs",
        "/redoc",
        "/openapi.json",
    }
)


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of a single sliding-window rate-limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class SlidingWindowRateLimiter:
    """Thread-safe, bounded-memory sliding-window rate limiter."""

    def __init__(
        self,
        max_keys: int = 10000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be at least 1.")
        self._max_keys = max_keys
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], tuple[int, deque[float]]] = {}
        self._ops_since_prune = 0

    def _prune_expired_locked(self, now: float) -> None:
        expired_keys = [
            bucket_key
            for bucket_key, (win_sec, dq) in self._buckets.items()
            if not dq or dq[-1] <= (now - win_sec)
        ]
        for bucket_key in expired_keys:
            del self._buckets[bucket_key]

    def allow(
        self,
        group: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        """Check and record one request against the (group, key) sliding window."""
        now = self._clock()
        cutoff = now - window_seconds
        bucket_key = (group, key)

        with self._lock:
            self._ops_since_prune += 1
            if self._ops_since_prune >= 256 or len(self._buckets) >= self._max_keys:
                self._prune_expired_locked(now)
                self._ops_since_prune = 0

            entry = self._buckets.get(bucket_key)
            if entry is not None:
                _, dq = entry
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                self._buckets[bucket_key] = (window_seconds, dq)
            else:
                if len(self._buckets) >= self._max_keys:
                    # Capacity-pressure rejection: never evict an active bucket
                    # to admit a new key; retry_after is a conservative estimate
                    # rather than an exact bucket-expiry prediction.
                    return RateLimitDecision(
                        allowed=False,
                        limit=limit,
                        remaining=0,
                        retry_after=max(1, int(window_seconds)),
                    )
                dq = deque()
                self._buckets[bucket_key] = (window_seconds, dq)

            if len(dq) >= limit:
                oldest = dq[0]
                retry_after = max(1, int(math.ceil((oldest + window_seconds) - now)))
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    retry_after=retry_after,
                )

            dq.append(now)
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=max(0, limit - len(dq)),
                retry_after=0,
            )

    def key_count(self) -> int:
        """Return current number of retained buckets (for monitoring/tests)."""
        with self._lock:
            return len(self._buckets)


def classify_route_group(
    method: str,
    path: str,
    settings: BackendSettings,
) -> tuple[str, int, bool] | None:
    """Return ``(group_name, limit, prefer_user_key)`` or ``None`` if exempt."""
    upper_method = method.upper()
    if upper_method == "OPTIONS" or path in _EXEMPT_PATHS:
        return None
    if not path.startswith("/api/v1/"):
        return None

    if upper_method in {"GET", "HEAD"}:
        return ("read", settings.rate_limit_read_requests, True)

    if upper_method == "POST" and path in {"/api/v1/auth/login", "/api/v1/auth/register"}:
        return ("auth", settings.rate_limit_auth_requests, False)

    if (
        (upper_method == "POST" and _UPLOAD_URL_RE.match(path))
        or (upper_method == "PUT" and _UPLOAD_PUT_RE.match(path))
        or (upper_method == "POST" and _UPLOAD_CONFIRM_RE.match(path))
    ):
        return ("upload", settings.rate_limit_upload_requests, True)

    if upper_method == "POST" and _JOB_SUBMIT_RE.match(path):
        return ("jobs", settings.rate_limit_job_requests, True)

    if (
        (upper_method == "POST" and path in {"/api/v1/auth/logout", "/api/v1/projects"})
        or (upper_method == "DELETE" and _PROJECT_DELETE_RE.match(path))
        or (upper_method == "POST" and _DATASET_MAPPING_RE.match(path))
    ):
        return ("write", settings.rate_limit_upload_requests, True)

    if upper_method in _WRITE_METHODS:
        # Never classify arbitrary POST/PUT/PATCH/DELETE operations as reads.
        return ("write_unclassified", settings.rate_limit_job_requests, True)

    return ("read", settings.rate_limit_read_requests, True)


def _extract_user_rate_key(request: Request, settings: BackendSettings) -> str | None:
    """Derive a non-secret ``user:<id>`` key from a valid Bearer JWT, if present."""
    auth_header = request.headers.get("authorization")
    if not auth_header:
        return None
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    try:
        payload = decode_access_token(token.strip(), settings)
        user_id = int(payload["sub"])
        return f"user:{user_id}"
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        return None


class RateLimitMiddleware(BaseHTTPMiddleware):
    """FastAPI middleware enforcing per-route-group sliding-window limits."""

    def __init__(
        self,
        app: ASGIApp,
        settings: BackendSettings,
        limiter: SlidingWindowRateLimiter | None = None,
    ) -> None:
        super().__init__(app)
        self._settings = settings
        self._limiter = limiter or SlidingWindowRateLimiter(
            max_keys=settings.rate_limit_max_keys
        )

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if not self._settings.rate_limit_enabled:
            return await call_next(request)

        classified = classify_route_group(
            request.method, request.url.path, self._settings
        )
        if classified is None:
            return await call_next(request)

        group, limit, prefer_user_key = classified
        client_key: str | None = None
        if prefer_user_key:
            client_key = _extract_user_rate_key(request, self._settings)
        if client_key is None:
            client_ip = resolve_client_ip(request, self._settings.trusted_proxies)
            client_key = f"ip:{client_ip}"

        decision = self._limiter.allow(
            group=group,
            key=client_key,
            limit=limit,
            window_seconds=self._settings.rate_limit_window_seconds,
        )
        if not decision.allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please retry later."},
                headers={"Retry-After": str(decision.retry_after)},
            )

        return await call_next(request)
