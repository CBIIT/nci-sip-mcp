"""Cache hints for the content and status results the server currently emits."""

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from .permissions import secured

LONG_TTL_MS = 86_400_000
SHORT_TTL_MS = 3_600_000
_decision: ContextVar[dict[str, int | str]] = ContextVar("cache_decision")


def private_cache_hint() -> dict[str, int | str]:
    """Return a fresh private, zero-TTL hint."""
    return {"ttlMs": 0, "cacheScope": "private"}


@contextmanager
def cache_call() -> Iterator[dict[str, int | str]]:
    # A distinct mutable carrier lets SDK worker threads return the declared policy
    # to the calling task; ContextVar assignments in a worker would not propagate.
    decision: dict[str, int | str] = {}
    token = _decision.set(decision)
    try:
        yield decision
    finally:
        _decision.reset(token)


def select_cache_hint(
    *,
    resolution: bool,
    unpinned: bool = False,
    computed: bool = False,
    implicit: bool = False,
) -> None:
    """Declare the current response's class at its producer, never from serialized content."""

    decision = _decision.get()
    if any((computed, implicit, secured())):
        decision.update(private_cache_hint())
        return
    ttl = 0 if resolution else SHORT_TTL_MS if unpinned else LONG_TTL_MS
    decision.update(ttlMs=ttl, cacheScope="public")


@contextmanager
def invocation_policy(*, resolution: bool | None) -> Iterator[None]:
    """Open a cache scope, applying a registry default only when supplied."""

    with cache_call() if _decision.get(None) is None else nullcontext():
        if resolution is not None:
            select_cache_hint(resolution=resolution)
        yield
