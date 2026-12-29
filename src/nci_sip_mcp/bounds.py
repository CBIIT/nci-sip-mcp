"""Invocation deadlines, tool attempt ceilings and local traversal limits (A5)."""

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from .errors import PlatformError


class CallDeadlineError(PlatformError):
    """The invocation cannot start more work within its elapsed-time allowance."""

    def __init__(self, attempts: int, surface: str | None, figures: tuple[int, int, int]) -> None:
        self.figures = figures
        super().__init__(
            "upstream_unavailable",
            "The call exhausted its elapsed-time budget. Retry later or ask for less work.",
            **({"surface": surface} if surface else {}),
            attempts=attempts,
        )


class ApiWaitLimitError(PlatformError):
    """A shared API wait cannot fit. Unlike traversal expiry this is never partial."""

    @classmethod
    def rate(cls, deadline: Deadline) -> ApiWaitLimitError:
        limit, elapsed, _ = deadline.figures()
        return cls(
            "bound_exceeded",
            "The upstream API wait exceeds the call budget. Retry later or ask for less work.",
            bound="deadline",
            limit=limit,
            reached=elapsed,
        )


class ToolAttemptLimitError(PlatformError):
    """The shared tool ceiling refused an attempt before transport entry."""

    def __init__(self, attempts: int) -> None:
        super().__init__(
            "bound_exceeded",
            "The tool call reached its outbound request limit. Ask for less work.",
            bound="requests",
            limit=MAX_TRAVERSAL_REQUESTS,
            reached=attempts,
        )


@dataclass(slots=True)
class Deadline:
    seconds: float
    # Resolve the shared clock at invocation time, not when the class is imported.
    started: float = field(default_factory=lambda: monotonic())  # noqa: PLW0108
    attempts: int = 0
    surface: str | None = None
    tool_call: bool = False

    def remaining(self) -> float:
        return self.seconds - (monotonic() - self.started)

    def check(self, wait: float = 0) -> None:
        if self.remaining() <= wait:
            raise CallDeadlineError(self.attempts, self.surface, self.figures())

    def check_attempt_limit(self) -> None:
        if self.tool_call and self.attempts >= MAX_TRAVERSAL_REQUESTS:
            # Do not let a local traversal handler convert this refusal to a partial result.
            raise ToolAttemptLimitError(self.attempts)

    def request(self, surface: str) -> None:
        self.surface = surface
        self.check()
        self.check_attempt_limit()
        self.attempts += 1

    def figures(self) -> tuple[int, int, int]:
        return int(self.seconds * 1000), int((monotonic() - self.started) * 1000), 0


_deadline: ContextVar[Deadline | None] = ContextVar("call_deadline", default=None)


def current_deadline() -> Deadline | None:
    return _deadline.get()


def check_deadline() -> None:
    if deadline := current_deadline():
        deadline.check()


def deadline_description(seconds: float) -> str:
    """One client-visible contract, shared by every deadline-bound tool description."""
    return (
        f"Call elapsed-time budget: {seconds:g} s by default, shared across upstream work. "
        "If an API wait cannot fit, overload recovery returns upstream_unavailable with "
        "retryAfter; a configured rate returns bound_exceeded (deadline). Neither is partial. "
        "A stalled body read may overrun by its open-time socket timeout, capped by "
        "NCI_SIP_TIMEOUT_SECONDS (NCI_SIP_MATCH_TIMEOUT_SECONDS for matching); DNS/connection "
        "setup is not a hard real-time cutoff. Parent/child hierarchy and neighborhood walks "
        "preserve verified partial results without nextCursor: the first bound remains, else "
        "truncation.bound is deadline with limit/reached in ms; before a verified start, "
        "upstream_unavailable. Ask for less depth/fewer kinds or retry."
    )


@contextmanager
def deadline_scope(seconds: float, *, tool_call: bool = False) -> Iterator[None]:
    token = _deadline.set(current_deadline() or Deadline(seconds, tool_call=tool_call))
    try:
        yield
    finally:
        _deadline.reset(token)


DEFAULT_MAX_DEPTH = 2
DEFAULT_MAX_NODES = 200
DEFAULT_MAX_EDGES = 1000
HARD_MAX_DEPTH = 4
HARD_MAX_NODES = 1000
HARD_MAX_EDGES = 5000
# Preserve the existing traversal allowance as the tool-wide ceiling. The #1383 boundary
# proof reached this cap in hierarchy replay; #1246 estimates ~49 s for 200 fresh EVS setups
# alone. Remeasure per-tool fan-out and same-origin setup cost before changing the allowance.
MAX_TRAVERSAL_REQUESTS = 200
HARD_MAX_PER_KIND = 1000
# RFC 9110 §9.2.2 and the #1383 decision: one initial attempt and at most one replay.
# Review provider semantics and measured recovery before considering any exception.
MAX_REPLAYABLE_ATTEMPTS = 2
# EVS accepts 1,000 codes, but its deployed URL ceiling is lower (see ARCHITECTURE.md).
HARD_MAX_BATCH_CODES = 650
MAX_BATCH_TARGET_BYTES = 7000


def clamp_limits(max_depth: int, max_nodes: int) -> tuple[int, int]:
    return min(max(max_depth, 0), HARD_MAX_DEPTH), min(max(max_nodes, 1), HARD_MAX_NODES)


def clamp_edge_limit(max_edges: int) -> int:
    return min(max(max_edges, 1), HARD_MAX_EDGES)


def _utf8_size(record: Mapping[str, Any]) -> int:
    text = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
    return len(text.encode("utf-8", "surrogatepass"))


def check_repeated_size(
    requested: Sequence[str], found: Mapping[str, Mapping[str, Any]], limit: int
) -> None:
    """Hold repeated records, as returned, to the limit their upstream response had to meet."""
    if len(requested) == len(set(requested)):
        return
    sizes = {code: _utf8_size(raw) for code, raw in found.items()}
    reached = sum(sizes.get(code, 0) for code in requested)
    if reached > limit:
        raise PlatformError(
            "bound_exceeded",
            f"The repeated records total more than {limit:,} bytes, the response limit. Ask for "
            "each code once, or split the codes.",
            bound="response_bytes",
            limit=limit,
            reached=reached,
        )


class RequestBudgetError(RuntimeError):
    """Another request would exceed the call's allowance; that request was not sent."""

    def __init__(self, limit: int, reached: int) -> None:
        super().__init__("The traversal exhausted its outbound request allowance")
        self.details = {"bound": "requests", "limit": limit, "reached": reached}


@dataclass
class Budget:
    depth: int = DEFAULT_MAX_DEPTH
    requests: int = MAX_TRAVERSAL_REQUESTS
    nodes: int = DEFAULT_MAX_NODES
    edges: int = DEFAULT_MAX_EDGES
    per_kind: int | None = None
    # Hierarchy uses the node allowance as a page window, not an omission bound.
    paged: bool = False
    attempts: int = field(default=0, init=False)
    added_by_kind: Counter[str] = field(default_factory=Counter, init=False)
    exhausted: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.depth, self.nodes = clamp_limits(self.depth, self.nodes)
        self.edges = clamp_edge_limit(self.edges)
        if self.per_kind is not None:
            self.per_kind = min(self.per_kind, HARD_MAX_PER_KIND)

    def check_request(self) -> None:
        if self.attempts >= self.requests:
            self.exhausted = True
            raise RequestBudgetError(self.requests, self.attempts)

    def request(self) -> None:
        self.check_request()
        self.attempts += 1

    def node_bound(self, total: int, kind: str) -> str | None:
        if total >= self.nodes:
            return "nodes"
        if self.per_kind is not None and self.added_by_kind[kind] >= self.per_kind:
            return "kind_budget"
        return None


_budget: ContextVar[Budget | None] = ContextVar("traversal_budget", default=None)


def current_budget() -> Budget | None:
    return _budget.get()


@contextmanager
def budgeted(budget: Budget) -> Iterator[None]:
    token = _budget.set(budget)
    try:
        yield
    finally:
        _budget.reset(token)
