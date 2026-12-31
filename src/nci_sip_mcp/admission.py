"""Per-process MCP admission before the SDK dispatches a producer to a worker."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from threading import Lock
from typing import TYPE_CHECKING

from .errors import PlatformError

if TYPE_CHECKING:
    from .validation import AdmissionBound

# 207/second would have refused supported starts in the fixed-arrival replay
# (#1383 comment 7929870678). The owner chose 290 with headroom (comment 7929913567).
# Remeasure fast serial and shared-client bursts before changing this local limit.
MAX_TOOL_STARTS = 290
START_WINDOW_MS = 1000
# The same decision reserves 12 slots across tools and resources for local overload
# protection. Remeasure worker lifetimes, shared clients and readiness before raising it.
MAX_CONCURRENT_CALLS = 12


class AdmissionRefusedError(PlatformError):
    def __init__(self, bound: AdmissionBound, limit: int, reached: int) -> None:
        super().__init__(
            "bound_exceeded",
            "The MCP server is at its local admission limit. Back off and retry.",
            bound=bound,
            limit=limit,
            reached=reached,
            **({"windowMs": START_WINDOW_MS} if bound == "tool_starts_per_window" else {}),
        )


class Admission:
    def __init__(self) -> None:
        self.lock = Lock()
        self.active = 0
        self._starts: deque[int] = deque()
        self._limits: tuple[int, int] | None = None

    def configure(self, max_calls: int, tool_starts: int) -> None:
        # A second adapter must neither reset the window nor change another adapter's limits.
        with self.lock:
            if self._limits is None:
                self._limits = max_calls, tool_starts
            elif self._limits[0] != max_calls:
                raise ValueError("NCI_SIP_MAX_CONCURRENT_CALLS must agree across process adapters")
            elif self._limits[1] != tool_starts:
                raise ValueError(
                    "NCI_SIP_TOOL_STARTS_PER_SECOND must agree across process adapters"
                )

    def admit(self, *, tool: bool) -> Slot:
        with self.lock:
            max_calls, tool_starts = self._limits or (MAX_CONCURRENT_CALLS, MAX_TOOL_STARTS)
            if self.active >= max_calls:
                raise AdmissionRefusedError("concurrent_mcp_calls", max_calls, self.active)
            if tool:
                self._start_tool(time.monotonic_ns(), tool_starts)
            self.active += 1
            return Slot(self)

    def _start_tool(self, now: int, limit: int) -> None:
        cutoff = now - START_WINDOW_MS * 1_000_000
        while self._starts and self._starts[0] <= cutoff:
            self._starts.popleft()
        if len(self._starts) >= limit:
            raise AdmissionRefusedError("tool_starts_per_window", limit, len(self._starts))
        self._starts.append(now)


class Slot:
    """The dispatcher owns the slot until a worker claims it or dispatch ends."""

    def __init__(self, owner: Admission) -> None:
        self._owner = owner
        self._claimed = False
        self._released = False

    def _claim(self) -> bool:
        with self._owner.lock:
            if self._released:
                return False
            self._claimed = True
            return True

    def run[T](self, work: Callable[[], T]) -> T | None:
        if not self._claim():
            return None  # The dispatcher was cancelled before this worker got to run.
        try:
            return work()
        finally:
            self.release(worker=True)

    def release(self, *, worker: bool) -> None:
        with self._owner.lock:
            if not self._released and worker == self._claimed:
                self._released = True
                self._owner.active -= 1
