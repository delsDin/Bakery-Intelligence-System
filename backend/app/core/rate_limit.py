from collections import defaultdict, deque
import time

from fastapi import HTTPException, status

from app.core.config import settings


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

    def _prune(self, key: str, now: float) -> deque[float]:
        _, window = self._get_limits()
        bucket = self._attempts[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        return bucket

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
        bucket = self._prune(key, now)
        bucket.append(now)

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

