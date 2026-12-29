"""One rolling start window and overload recovery shared by the clients of an API."""

from collections import deque
from threading import Lock

from . import bounds

# Skip two complete start windows on overload, even without usable server advice.
# Reassess against provider recovery and observed refusals, not single-call throughput.
MIN_API_PAUSE_SECONDS = 2.0
# Limit local backoff and the wait this call will accept for a retry, never server advice
# to other callers. Recheck provider retry guidance before changing the existing ceiling.
MAX_RETRY_DELAY_SECONDS = 60.0
# A trial has no known completion time. Recheck without holding the lock or spinning;
# trade off worker wakeups against added latency if trial contention becomes material.
TRIAL_RECHECK_SECONDS = 0.05


class ApiStarts:
    """The caller holds lock across delay, its other admission checks and record only."""

    def __init__(self, limit: int | None) -> None:
        self.lock = Lock()
        self._limit = limit
        self._starts: deque[float] = deque()
        self._rate = 1
        self._success: float | None = None
        # A configured server starts with one trial. An uncapped one needs a trial
        # only after an actual overload, and does not climb afterwards.
        self._until: float | None = 0.0 if limit is not None else None
        self._trial = False
        self._backoff = 0.0
        self._generation = 0

    def delay(self) -> float:
        if self._trial:
            return TRIAL_RECHECK_SECONDS
        if self._until is not None:
            return max(0.0, self._until - bounds.monotonic())
        return self._window_delay(bounds.monotonic(), self._limit) if self._limit else 0.0

    def _window_delay(self, now: float, limit: int) -> float:
        while self._starts and self._starts[0] + 1 <= now:
            self._starts.popleft()
        if self._success is not None and self._success + 1 <= now:
            self._rate = min(limit, self._rate * 2)
            self._success = None
            self._generation += 1
        return self._starts[0] + 1 - now if len(self._starts) >= self._rate else 0.0

    def record(self) -> int:
        if self._limit is not None:
            self._starts.append(bounds.monotonic())
        self._trial = self._until is not None
        return self._generation

    def overload(self, generation: int, retry_after: float | None) -> None:
        with self.lock:
            # Even an older request can extend the hold, but it cannot fail a newer trial.
            self._pause(
                retry_after or 0.0, failed_trial=generation == self._generation and self._trial
            )

    def _pause(self, advice: float, *, failed_trial: bool) -> None:
        if failed_trial:
            self._backoff = min(MAX_RETRY_DELAY_SECONDS, self._backoff * 2)
        self._backoff = max(MIN_API_PAUSE_SECONDS, self._backoff)
        until = bounds.monotonic() + max(self._backoff, advice)
        self._until = max(self._until or 0.0, until)
        self._generation += 1
        self._trial = False
        self._success = None
        self._rate = 1
        self._starts.clear()  # The pause outlasts the whole rolling window.

    def finish(self, generation: int, success: bool) -> None:
        with self.lock:
            if generation != self._generation:
                return
            if self._trial and not success and self._backoff:
                self._pause(0.0, failed_trial=True)
                return
            self._trial = False
            self._until = None
            self._backoff = 0.0
            if success and self._success is None:
                self._begin_step()

    def _begin_step(self) -> None:
        if self._limit is not None and self._rate < self._limit:
            self._success = bounds.monotonic()
