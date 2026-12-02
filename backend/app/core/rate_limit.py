from collections import defaultdict, deque
import time

from fastapi import HTTPException, status

from app.core.config import settings


class LoginRateLimiter:
    """Limiteur en mémoire à fenêtre glissante pour les tentatives de connexion."""

    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        window = settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
        bucket = self._attempts[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        return bucket

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        if len(bucket) >= settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Trop de tentatives de connexion. Veuillez réessayer plus tard.",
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


login_rate_limiter = LoginRateLimiter()

