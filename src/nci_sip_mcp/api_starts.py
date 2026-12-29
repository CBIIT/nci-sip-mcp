"""One rolling start window and overload recovery shared by the clients of an API."""

import math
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
# Near its deadline a caller rechecks sooner, so that a trial can still finish in time for it.
# This floor ends the halving; keep it well above the cost of one wakeup.
MIN_TRIAL_RECHECK_SECONDS = 0.005


class ApiStarts:
    """The caller holds lock across the waits, its other admission checks and record only."""

    def __init__(self, limit: int | None) -> None:
        self.lock = Lock()
        self.limit = limit
        self._starts: deque[float] = deque()
        self._rate = 1
        self._success: float | None = None
        # A configured server starts with one trial. An uncapped one needs a trial
        # only after an actual overload, and does not climb afterwards.
        self._until: float | None = 0.0 if limit is not None else None
        self._withhold_pause = False
        # The generation of the trial in flight. Later overloads move the current one on.
        self._trial: int | None = None
        self._backoff = 0.0
        self._generation = 0

    @property
    def in_trial(self) -> bool:
        """One request tries the API again; nobody can know when it finishes."""
        return self._trial is not None

    @property
    def recovering(self) -> bool:
        """Overload recovery includes its trial, unlike a configured rate's startup trial."""
        return self._backoff > 0

    def pause(self) -> float:
        """What is left of an overload hold. Nothing but time shortens it."""
        return 0.0 if self._until is None else max(0.0, self._until - bounds.monotonic())

    def retry_after(self) -> int | None:
        """Whole seconds to report, not the raw header or a countdown from a secret."""
        pause = self.pause()
        if pause and (self._withhold_pause or not math.isfinite(pause)):
            return None
        return math.ceil(pause)

    def delay(self) -> float:
        """The known wait before the next start, without the open end of a trial in flight."""
        if self._until is not None or not self.limit:
            return self.pause()
        return self._window_delay(bounds.monotonic(), self.limit)

    def _window_delay(self, now: float, limit: int) -> float:
        while self._starts and self._starts[0] + 1 <= now:
            self._starts.popleft()
        if self._success is not None and self._success + 1 <= now:
            self._rate = min(limit, self._rate * 2)
            self._success = None
            self._generation += 1
        return self._starts[0] + 1 - now if len(self._starts) >= self._rate else 0.0

    def record(self) -> int:
        if self.limit is not None:
            self._starts.append(bounds.monotonic())
        if self._until is not None:
            self._trial = self._generation
        return self._generation

    def overload(self, generation: int, retry_after: float | None, *, sensitive: bool) -> None:
        with self.lock:
            # Even an older request can extend the hold, but it cannot end or fail a newer trial.
            self._pause(
                retry_after or 0.0, failed_trial=self._end_trial(generation), sensitive=sensitive
            )

    def _end_trial(self, generation: int) -> bool:
        """Whether this request was the trial in flight, which its answer ends."""
        if generation != self._trial:
            return False
        self._trial = None
        return True

    def _pause(self, advice: float, *, failed_trial: bool, sensitive: bool = False) -> None:
        if failed_trial:
            self._backoff = min(MAX_RETRY_DELAY_SECONDS, self._backoff * 2)
        self._backoff = max(MIN_API_PAUSE_SECONDS, self._backoff)
        until = bounds.monotonic() + max(self._backoff, advice)
        # Other clients in the group may not have the credential needed to redact this hold.
        if self._until is None or until > self._until:
            self._until = until
            self._withhold_pause = sensitive
        elif until == self._until and sensitive:
            self._withhold_pause = True
        self._generation += 1
        self._success = None
        self._rate = 1
        self._starts.clear()  # The pause outlasts the whole rolling window.

    def finish(self, generation: int, success: bool) -> None:
        with self.lock:
            if self._end_trial(generation) and not success and self._backoff:
                self._pause(0.0, failed_trial=True)
                return
            if generation != self._generation:
                return  # An overload since this start owns the hold, whatever this answer says.
            self._until = None
            self._backoff = 0.0
            if success and self._success is None:
                self._begin_step()

    def _begin_step(self) -> None:
        if self.limit is not None and self._rate < self.limit:
            self._success = bounds.monotonic()
