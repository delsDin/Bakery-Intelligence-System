from collections import defaultdict, deque
import time

from fastapi import HTTPException, status
from starlette.requests import HTTPConnection

from app.core.config import settings


def get_client_ip(request: HTTPConnection) -> str:
    """Extrait l'IP client HTTP ou WebSocket sans faire confiance à X-Forwarded-For hors proxies de confiance."""
    direct_host = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("X-Forwarded-For")
    trusted = {h.strip() for h in (settings.TRUSTED_PROXY_HOSTS or "").split(",") if h.strip()}
    if forwarded and direct_host in trusted:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        for hop in reversed(hops):
            if hop not in trusted:
                return hop
        if hops:
            return hops[0]
    return direct_host


class SlidingWindowRateLimiter:
    """Limiteur générique en mémoire à fenêtre glissante."""

    def __init__(self, max_requests: int | None = None, window_seconds: int | None = None) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._max_requests = max_requests
        self._window_seconds = window_seconds

    def _get_limits(self) -> tuple[int, int]:
        max_req = self._max_requests if self._max_requests is not None else settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS
        window = self._window_seconds if self._window_seconds is not None else settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
        return max_req, window

    _MAX_TRACKED_KEYS = 10_000

    def _prune(self, key: str, now: float) -> deque[float]:
        _, window = self._get_limits()
        bucket = self._attempts.get(key)
        if bucket is None:
            return deque()
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if not bucket:
            self._attempts.pop(key, None)
            return deque()
        return bucket

    def _sweep_if_needed(self, now: float) -> None:
        if len(self._attempts) <= self._MAX_TRACKED_KEYS:
            return
        _, window = self._get_limits()
        expired_keys = [k for k, b in self._attempts.items() if not b or now - b[-1] > window]
        for k in expired_keys:
            self._attempts.pop(k, None)

    def check(self, key: str, detail: str = "Trop de tentatives. Veuillez réessayer plus tard.") -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        max_req, _ = self._get_limits()
        if len(bucket) >= max_req:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=detail,
            )

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        self._sweep_if_needed(now)
        bucket = self._prune(key, now)
        bucket.append(now)
        self._attempts[key] = bucket

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._attempts.clear()
        else:
            self._attempts.pop(key, None)


LoginRateLimiter = SlidingWindowRateLimiter
login_rate_limiter = SlidingWindowRateLimiter()
assistant_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.ASSISTANT_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=settings.ASSISTANT_RATE_LIMIT_WINDOW_SECONDS,
)
tracking_rate_limiter = SlidingWindowRateLimiter(max_requests=120, window_seconds=60)
guest_order_rate_limiter = SlidingWindowRateLimiter(max_requests=20, window_seconds=300)
notification_send_rate_limiter = SlidingWindowRateLimiter(max_requests=60, window_seconds=60)
promotion_public_rate_limiter = SlidingWindowRateLimiter(max_requests=30, window_seconds=60)

