"""Request-scoped telemetry, with redaction before a record reaches logging (A6)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from .errors import correlated, current_correlation_id, is_error_record
from .validation import MAX_ARGUMENT_ENTRIES, ReleaseSelection

if TYPE_CHECKING:
    from .results import ReleaseSelectionRecord

type AuditClass = Literal["plain", "hash"]
logger = logging.getLogger(__name__)
# An entry of its own for each unclassified argument costs two hashes and about 160 bytes. No tool
# has more than 10 arguments, so more than this is no real call. Reassess if a tool needs more.
MAX_AUDITED_UNCLASSIFIED = 32
# Plain arguments are codes, versions and choices; the longest recorded code has 47 characters.
# Longer text is refused input, so its hash is enough. Reassess if a real identifier is longer.
MAX_AUDITED_TEXT = 256
# An accepted list of codes stays below the 7,000-byte request, so a longer list than this is
# refused input and its hash is enough. Reassess if a tool sends plain lists in a request body.
MAX_AUDITED_LIST_TEXT = 32_768


def compact(value: Any, *, ascii_only: bool = False) -> str:
    return json.dumps(
        _finite_numbers(value),
        ensure_ascii=ascii_only,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )


def _finite_numbers(value: Any) -> Any:
    # Valid JSON exponents can overflow during parsing. Preserve their diagnostic
    # meaning as strings instead of emitting invalid JSON or losing the audit record.
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _finite_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite_numbers(item) for item in value]
    return value


def hashed(value: Any) -> dict[str, str]:
    # Text can hold half of a surrogate pair, which plain UTF-8 refuses.
    encoded = compact(value).encode("utf-8", "surrogatepass")
    return {"sha256": hashlib.sha256(encoded).hexdigest()}


def _plain(value: Any) -> Any:
    """Short scalars and lists of them in clear; anything else is refused input, so its hash."""
    if isinstance(value, list) and _plain_list(value):
        return [_plain(item) for item in value]
    return value if _writable(value) else hashed(value)


def _writable(value: Any) -> bool:
    if isinstance(value, str):
        return len(value) <= MAX_AUDITED_TEXT and not re.search("[\ud800-\udfff]", value)
    return not isinstance(value, list | dict)


def _plain_list(value: list[Any]) -> bool:
    if len(value) > MAX_ARGUMENT_ENTRIES or any(isinstance(item, list | dict) for item in value):
        return False
    return sum(len(str(item)) for item in value) <= MAX_AUDITED_LIST_TEXT


def timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def secrets(license_key: str | None, credential: str | None) -> tuple[str, ...]:
    values = [license_key, credential]
    if credential:
        values.append(base64.b64encode(credential.encode()).decode())
        values.append(credential.partition(":")[2])
    return tuple(sorted((value for value in values if value), key=len, reverse=True))


def _redact(value: Any, hidden: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for secret in hidden:
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {_redact(key, hidden): _redact(item, hidden) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(item, hidden) for item in value]
    return value


def parameters(arguments: Mapping[str, Any], classes: Mapping[str, AuditClass]) -> dict[str, Any]:
    known = {
        name: _plain(value) if classes[name] == "plain" else hashed(value)
        for name, value in arguments.items()
        if name in classes
    }
    unclassified = {name: value for name, value in arguments.items() if name not in classes}
    return known | _unclassified_entries(unclassified)


def _unclassified_entries(arguments: Mapping[str, object]) -> dict[str, object]:
    # Unknown fields are untrusted too: neither their names nor values become free text.
    if len(arguments) > MAX_AUDITED_UNCLASSIFIED:
        return {"unclassifiedArguments": {"count": len(arguments), **hashed(arguments)}}
    return {compact(hashed(name)): hashed(value) for name, value in arguments.items()}


def emit(destination: logging.Logger, level: int, event: str, **fields: Any) -> None:
    active = _active.get()
    record = {
        "timestamp": timestamp(),
        "level": logging.getLevelName(level),
        "event": event,
        "correlationId": current_correlation_id(),
        **fields,
    }
    record = _redact(record, active.hidden if active else ())
    # Escaped, because some log readers end a line at U+0085, U+2028 or U+2029.
    destination.log(level, compact(record, ascii_only=True), extra={"structured": record})


class JsonFormatter(logging.Formatter):
    """External diagnostics share the format without exposing their arbitrary messages."""

    def format(self, record: logging.LogRecord) -> str:
        structured = record.__dict__.get("structured")
        if structured is not None:
            return compact(structured, ascii_only=True)
        active = _active.get()
        fallback = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": "diagnostic",
            "correlationId": current_correlation_id(),
            "messageHash": hashed(record.getMessage())["sha256"],
        }
        return compact(_redact(fallback, active.hidden if active else ()))


def _releases(value: Any) -> list[dict[str, Any]]:
    return list({compact(item): item for item in _release_items(value)}.values())


def _release_items(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _release_items(item)
    elif isinstance(value, dict):
        yield from _object_releases(value)


def _object_releases(value: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if own := _release_ref(value.get("provenance")):
        yield own
    for key, item in value.items():
        # Raw upstream payloads are not platform envelopes and may contain arbitrary fields.
        if key not in {"raw", "provenance"}:
            yield from _release_items(item)


def _release_ref(provenance: Any) -> dict[str, Any] | None:
    if not isinstance(provenance, dict):
        return None
    release = provenance.get("release")
    return release if isinstance(release, dict) else None


@dataclass(frozen=True)
class _Summary:
    """What the record states of a whole result; making it reads every value of the result."""

    size: int
    releases: list[dict[str, Any]]
    withheld: list[str]


def _summary(result: object, text: str) -> _Summary:
    return _Summary(len(text.encode("utf-8")), _releases(result), sorted(_withheld_keys(result)))


def _outcome(result: Mapping[str, Any], summary: _Summary) -> dict[str, Any]:
    return {
        "responseCode": result["error"]["code"] if is_error_record(result) else "ok",
        "resultSize": summary.size,
        "truncation": result.get("truncation"),
        # match_data_elements, match_value_meanings, harmonize_data_dictionary and
        # get_release_alignment set it: numbers and positions, never caller or source text.
        **({"warning": result["warning"]} if "warning" in result else {}),
        **({"withheld": summary.withheld} if summary.withheld else {}),
    }


_NO_RESULT = {"responseCode": "internal_error", "resultSize": None, "truncation": None}


def _own_error(value: Mapping[str, Any]) -> bool:
    """Whether this call serialised the record; a source object may also hold only an "error"."""
    error = value.get("error")
    return (
        is_error_record(value)
        and isinstance(error, dict)
        and error.get("correlationId") == current_correlation_id()
    )


def _withheld_keys(value: object) -> set[str]:
    if isinstance(value, list):
        return set().union(*(_withheld_keys(item) for item in value))
    if not isinstance(value, dict):
        return set()
    if _own_error(value):
        return set(value["error"].get("details", {}).get("withheld", []))
    return set().union(
        *(_withheld_keys(item) for key, item in value.items() if key not in {"raw", "provenance"})
    )


@dataclass
class Audit:
    tool: str
    arguments: Mapping[str, Any]
    classes: Mapping[str, AuditClass]
    hidden: tuple[str, ...]
    started: float = field(default_factory=time.perf_counter)
    outbound_requests: int = 0
    result: dict[str, Any] | None = None
    summary: _Summary | None = None
    error_type: str | None = None
    release_source: ReleaseSelection | None = None
    selected_release: ReleaseSelectionRecord | None = None
    admission_method: str | None = None

    def finish(self) -> None:
        outcome, releases = _NO_RESULT, []
        if self.result is not None:
            summary = self._finished_summary(self.result)
            outcome, releases = _outcome(self.result, summary), summary.releases
        safe = parameters(self.arguments, self.classes)
        emit(
            logger,
            logging.INFO,
            "call_completed",
            tool=self.tool,
            parameters=safe,
            target={key: safe[key] for key in ("terminology", "context") if key in safe},
            release={
                "requested": safe.get("release"),
                "resolved": releases,
                **(
                    {"selection": self.release_source, "selected": self.selected_release}
                    if self.release_source
                    else {}
                ),
            },
            status="ok" if outcome["responseCode"] == "ok" else "error",
            errorType=self.error_type,
            outboundRequests=self.outbound_requests,
            **self._admission_fields(),
            **outcome,
            elapsedMs=(time.perf_counter() - self.started) * 1000,
        )

    def _finished_summary(self, result: Mapping[str, Any]) -> _Summary:
        # A late error replaces the result that was summarised; it is small.
        if self.summary is None or is_error_record(result):
            return _summary(result, compact(result))
        return self.summary

    def _admission_fields(self) -> dict[str, object]:
        if self.admission_method is None or self.result is None:
            return {}
        details = self.result["error"]["details"]
        return {"method": self.admission_method} | details


_active: ContextVar[Audit | None] = ContextVar("audit_call", default=None)


def release_selection(source: ReleaseSelection, selected: ReleaseSelectionRecord | None) -> None:
    """Retain the effective release even when the content request fails."""
    if active := _active.get():
        active.release_source, active.selected_release = source, selected


def summarise_result(result: object, text: str) -> None:
    """Summarise a result and its compact text in the worker thread that made them.

    The record is finished on the thread that serves every request, /health included. There, a
    walk through a large result would hold all of them.
    """
    if active := _active.get():
        active.summary = _summary(result, text)


def identify_tool(name: str) -> None:
    """Name the dispatched tool only after its authorization check."""

    if active := _active.get():
        active.tool = name


def requested() -> None:
    """Count one completed HTTP attempt, independently of the traversal allowance."""

    if active := _active.get():
        active.outbound_requests += 1


@contextmanager
def audited(
    tool: str,
    arguments: Mapping[str, Any],
    classes: Mapping[str, AuditClass],
    hidden: tuple[str, ...],
    correlation_id: object = None,
) -> Iterator[Audit]:
    # MCP owns the scope before validation; its registry invocation shares that scope.
    active = _active.get()
    inherited = current_correlation_id() if correlation_id is None else correlation_id
    with nullcontext() if active else correlated(inherited):
        record = active or Audit(tool, arguments, classes, hidden)
        token = _active.set(record)
        try:
            yield record
        except BaseException as exc:
            record.result = record.summary = None
            record.error_type = type(exc).__name__
            raise
        finally:
            try:
                if active is None:
                    record.finish()
            finally:
                _active.reset(token)
