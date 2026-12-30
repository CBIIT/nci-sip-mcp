"""One rolling start window and timed overload pause shared by the clients of an API."""

from collections import deque
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock

from . import bounds

# One busy API can otherwise occupy all 12 MCP slots (test_api_limiter_contract).
# Leave four for other work; reassess with mixed-service occupancy and refusals.
MAX_CONCURRENT_API_CALLS = 8
# Skip two start windows. Only this shortest pause permits a deadline-bound retry.
# Reassess against provider recovery and observed refusals, not single-call throughput.
MIN_API_PAUSE_SECONDS = 2
# Keep the 180 s recovery case in test_api_wait_errors, but never let one response
# suspend every caller indefinitely. Reassess with observed provider recovery times.
MAX_API_PAUSE_SECONDS = 180


@dataclass(frozen=True, slots=True)
class ApiLimits:
    max_calls: int = MAX_CONCURRENT_API_CALLS
    min_pause: int = MIN_API_PAUSE_SECONDS
    max_pause: int = MAX_API_PAUSE_SECONDS


DEFAULT_API_LIMITS = ApiLimits()


class ApiStarts:
    """Hold the lock for admission checks and recording, never for sleep or I/O."""

    def __init__(self, limit: int | None, limits: ApiLimits = DEFAULT_API_LIMITS) -> None:
        self.lock = Lock()
        self.limits = limits
        self.calls = BoundedSemaphore(limits.max_calls)
        self.limit = limit
        self._starts: deque[float] = deque()
        # The same instant becomes the recovery origin once the pause expires.
        self._pause_until: float | None = None

    def overload(self, retry_after: float) -> float:
        """Cap the group pause, but return the original request's uncapped retry time."""
        now = bounds.monotonic()
        delay = max(self.limits.min_pause, retry_after)
        until = now + min(self.limits.max_pause, delay)
        with self.lock:
            if self._pause_until is None or until > self._pause_until:
                self._pause_until = until
        return now + delay

    def pause(self) -> float:
        return (
            0.0 if self._pause_until is None else max(0.0, self._pause_until - bounds.monotonic())
        )

    def delay(self) -> float:
        """After the pause, wake on either a free start or an increase in allowance."""
        if self.limit is None:
            return 0.0
        now = bounds.monotonic()
        while self._starts and self._starts[0] + 1 <= now:
            self._starts.popleft()
        available = now + 1
        limit = self.limit
        if (pause_ended_at := self._pause_until) is not None:
            step = int(now - pause_ended_at)
            # Bound the shift even after a long idle period.
            if step < (limit - 1).bit_length():
                limit = 1 << step
                available = pause_ended_at + step + 1
        if len(self._starts) < limit:
            return 0.0
        return min(available, self._starts[0] + 1) - now

    def record(self) -> None:
        if self.limit is not None:
            self._starts.append(bounds.monotonic())
