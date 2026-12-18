"""Closed operator limits and exact loopback targets for HTTP fixture measurements."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from scripts.benchmark_records import shape
from scripts.vocabulary import HttpStop, RunStop, run_stop

DEFAULT_MAX_REQUESTS = 500


class RunStoppedError(Exception):
    """A bounded campaign stopped; the reason contains no endpoint or credential."""

    def __init__(self, reason: RunStop | HttpStop) -> None:
        self.reason: RunStop | HttpStop = run_stop(reason)
        super().__init__(self.reason)


def http_stop(status: int) -> HttpStop:
    """The stop reason of an HTTP error status, 400 to 599 only."""
    if not 400 <= status <= 599:  # noqa: PLR2004 - the HTTP error range
        raise ValueError("Only an HTTP error status stops a run")
    return HttpStop(f"http_{status}")


def _url_syntax(url: str) -> None:
    if any(character in url for character in ("?", "#", "\\", "%")):
        raise ValueError("Target must have an unambiguous path and no query or fragment")
    if any(character.isspace() or not character.isprintable() for character in url):
        raise ValueError("Target contains unsupported characters")


def _path(path: str) -> str:
    if not path or path == "/":
        return "/"
    if any(segment in {".", "..", ""} for segment in path[1:].split("/")):
        raise ValueError("Target path must be canonical")
    return path


def _normalized(url: str) -> str:
    _url_syntax(url)
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("Target must not contain credentials")
    host, port = parts.hostname, parts.port
    if parts.scheme != "http" or host not in {"127.0.0.1", "::1"}:
        raise ValueError("Target must use HTTP on a literal loopback address")
    authority = "[::1]" if host == "::1" else "127.0.0.1"
    if port not in (None, 80):
        authority += f":{port}"
    return urlunsplit(("http", authority, _path(parts.path), "", ""))


def approved_target(url: str, allowed: Sequence[str]) -> str:
    target = _normalized(url)
    if target not in {_normalized(item) for item in allowed}:
        raise ValueError("Target is not in the exact operator allowlist")
    return target


@dataclass(frozen=True)
class Limits:
    max_requests: int = DEFAULT_MAX_REQUESTS
    seconds: float = 120
    timeout: float = 15
    repetitions: int = 5
    warmups: int = 1

    def __post_init__(self) -> None:
        for name, low, high in (
            ("max_requests", 1, 1000),
            ("repetitions", 1, 20),
            ("warmups", 0, 3),
        ):
            _integer_limit(getattr(self, name), low, high, name)
        for name, high in (("seconds", 1200), ("timeout", 120)):
            _time_limit(getattr(self, name), high, name)

    @classmethod
    def from_dict(cls, value: Any) -> Limits:
        shape(value, {item.name for item in fields(cls)}, "limits")
        return cls(**value)


def _integer_limit(value: int, low: int, high: int, name: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Invalid benchmark field: limits.{name}")


def _time_limit(value: float, high: int, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= high:
        raise ValueError(f"Invalid benchmark field: limits.{name}")


class Budget:
    def __init__(
        self,
        limits: Limits,
        *,
        cancelled: threading.Event | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limits, self.clock = limits, clock
        self.cancelled = cancelled if cancelled is not None else threading.Event()
        self.deadline = clock() + limits.seconds
        self.requests = 0

    def remaining(self) -> float:
        if self.cancelled.is_set():
            raise RunStoppedError("cancelled")
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise RunStoppedError("deadline")
        return remaining

    def admit(self) -> None:
        self.remaining()
        if self.requests >= self.limits.max_requests:
            raise RunStoppedError("request_budget")
        self.requests += 1
