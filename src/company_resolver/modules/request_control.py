import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


class RateLimitExceeded(RuntimeError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("request rate limit exceeded")
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class RateLimitState:
    remaining: int
    reset_after_seconds: int


class RequestRateLimiter(Protocol):
    def check(self, key: str, *, limit: int) -> RateLimitState: ...


class InMemoryFixedWindowRateLimiter:
    """Process-local request control; distributed deployments should replace this adapter."""

    def __init__(
        self,
        *,
        window_seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if window_seconds < 1:
            raise ValueError("rate-limit window must be positive")
        self._window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, tuple[float, int]] = {}

    def check(self, key: str, *, limit: int) -> RateLimitState:
        if not key or limit < 1:
            raise ValueError("rate-limit key and positive limit are required")
        now = self._clock()
        with self._lock:
            started_at, count = self._windows.get(key, (now, 0))
            elapsed = now - started_at
            if elapsed >= self._window_seconds:
                started_at, count = now, 0
                elapsed = 0
            reset_after = max(1, int(self._window_seconds - elapsed))
            if count >= limit:
                raise RateLimitExceeded(reset_after)
            count += 1
            self._windows[key] = (started_at, count)
            return RateLimitState(remaining=limit - count, reset_after_seconds=reset_after)
