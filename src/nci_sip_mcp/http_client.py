"""The one HTTP client for the upstream platforms (docs/implementation-plan.md section 3.4).

JSON API requests carry `Accept: application/json`; explicit export text requests ask for HTML.
Both carry the correlation identifier of the call in progress (M7.1). A GET or identified Shared
SI SELECT may retry once on 5xx, 429, an unfinished 202 or 206, or transport failure, except TLS
certificate verification failure. The retry uses jittered backoff and honours Retry-After within
the wait cap and deadline.
Other POSTs are not retried. Every entered attempt is counted in the completion audit and
reported through structured diagnostics. A response is
classified before it is returned: a failure masked as a success is an `upstream_unavailable` error
(`upstream.parse_upstream_json`).
A credential is sent only to the platform the client was made for, and appears in no log record,
error message or error detail (A7.5).
HTTP protocol and transport failures use server-owned wording, never upstream exception text.
Every 3xx is refused without following Location or retrying, so one response cannot dispatch
unaccounted redirect hops or reuse an earlier hop's timeout.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import random
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import partial
from http import HTTPStatus
from http.client import HTTPException, HTTPResponse, IncompleteRead
from ipaddress import IPv6Address
from typing import TYPE_CHECKING, Any, BinaryIO, override
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, unquote, urlencode, urljoin, urlsplit
from urllib.request import (
    HTTPErrorProcessor,
    HTTPHandler,
    HTTPSHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    build_opener,
)

from . import bounds
from .api_starts import ApiStarts
from .audit import compact, emit, hashed, requested
from .bounds import (
    MAX_REPLAYABLE_ATTEMPTS,
    ApiWaitLimitError,
    CallDeadlineError,
    RequestBudgetError,
    ToolAttemptLimitError,
    check_deadline,
    current_budget,
    current_deadline,
)
from .errors import PlatformError, current_correlation_id, with_next_step
from .errors import RequestPolicyError as RequestPolicyError  # noqa: PLC0414 - public export.
from .errors import UpstreamError as UpstreamError  # noqa: PLC0414 - public export.
from .http_response import (
    FramedHTTPConnection,
    FramedHTTPSConnection,
    content_length,
    read_progress,
)
from .request_policy import (
    ControlledRequest,
    Exchange,
    RequestPolicy,
    current_request_policy,
)
from .request_policy import (
    using_request_policy as _using_request_policy,
)
from .upstream import parse_upstream_json
from .validation import LOOPBACK_HOSTS

if TYPE_CHECKING:
    from .results import CheckedErrorDetails
    from .validation import RedirectTarget

using_request_policy = _using_request_policy

logger = logging.getLogger(__name__)

# Match the same complete HTTP dates for scheduling and error details (RFC 9110 §5.6.7).
_HTTP_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_HTTP_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_HTTP_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:(?:[0-5][0-9]|60)"
_HTTP_DATE = re.compile(
    rf"(?:{_HTTP_DAY}, [0-9]{{2}} {_HTTP_MONTH} [0-9]{{4}} {_HTTP_TIME} GMT"
    rf"|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), "
    rf"[0-9]{{2}}-{_HTTP_MONTH}-[0-9]{{2}} {_HTTP_TIME} GMT"
    rf"|{_HTTP_DAY} {_HTTP_MONTH} [ 0-9][0-9] {_HTTP_TIME} [0-9]{{4}})"
)

# urlsplit separates fields but does not validate their syntax. Validate the reference
# before urljoin can repair an invalid absolute target by inheriting the request's host.
_PCHAR = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_URI_PATH = re.compile(rf"(?:{_PCHAR}|/)*")
_URI_QUERY_FRAGMENT = re.compile(rf"(?:{_PCHAR}|[/?])*")
_HTTP_AUTHORITY = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[^:[\]@]+)(?::[0-9]*)?")
_REGISTERED_HOST = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=-]+")
_DEFAULT_HTTP_PORTS = {"http": 80, "https": 443}

# The header of the correlation identifier until a platform defines its own (A6.2a).
CORRELATION_HEADER = "X-Correlation-ID"
# Success statuses whose body is not the whole answer. No request asks for a range or for
# deferred work, so passing one on would show missing content as absent.
_UNFINISHED = frozenset({HTTPStatus.ACCEPTED, HTTPStatus.PARTIAL_CONTENT})
# A backoff is waited between this share of its length and all of it.
MIN_BACKOFF_SHARE = 0.5
# Keep ordinary retry waits bounded even for excessive advice or configured backoff.
MAX_RETRY_DELAY_SECONDS = 60.0
_OVERLOAD = frozenset(
    {HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT}
)


class UpstreamUnavailableError(UpstreamError):
    """The platform could not be reached, or kept failing after the bounded retries."""


class UpstreamTimeoutError(UpstreamUnavailableError):
    """The platform did not answer within the timeout on any attempt."""


class UpstreamRejectedError(UpstreamError):
    """The platform refused the request with a status that a retry cannot change."""

    def __init__(self, message: str, /, *, body_message: str = "", **details: Any) -> None:
        super().__init__(message, **details)
        # Full body prose stays internal; EVS may extract the caller's requested identifier
        # into the existing structured error details, never the full prose into public wording.
        self.body_message = body_message


class UpstreamTooLargeError(UpstreamError):
    """The platform answered with more bytes than the configured response limit."""


class _Transient(Exception):  # noqa: N818 - control flow inside this module, never escapes
    """A normalized attempt failure with the information the retry loop needs."""

    def __init__(
        self,
        message: str,
        *,
        timed_out: bool = False,
        status: int | None = None,
        retry_after: str | None = None,
        retryable: bool = True,
        retry_at: float = 0.0,
        unresolved: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.unresolved = unresolved
        self.timed_out = timed_out
        self.status = status
        self.retry_after = retry_after
        self.retryable = retryable
        self.retry_at = retry_at

    def http_details(self, redact: Callable[[str], str]) -> dict[str, Any]:
        if self.status is None:
            return {}
        details: dict[str, Any] = {"status": self.status}
        retry_after = _retry_after_detail(self.retry_after, redact)
        if retry_after is not None:
            details["retryAfter"] = retry_after
        elif self.retry_after is not None:
            details["withheld"] = ["retryAfter"]
        return details


@dataclass(slots=True)
class _Attempt:
    """One request in flight: its number, and what it turned out to be, for the record."""

    number: int
    status: int | None = None
    failure: str | None = None
    error_type: str | None = None
    entered: bool = False
    refused_before_entry: bool = False
    retryable: bool = True
    retry_at: float = 0.0
    overload: tuple[int, str | None] | None = field(default=None, repr=False)
    wait_seconds: float = 0.0
    timeout: float = 0.0
    controlled: ControlledRequest | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class _TransportStart:
    enter: Callable[[], None]
    attempt: _Attempt
    observe: Callable[[int, str | None], None] | None = None

    def on_headers(self, status: int, retry_after: str | None) -> None:
        _require_transport_entry(self.attempt)
        if self.observe is None or self.attempt.status is not None:
            raise RequestPolicyError("accounting")
        self.attempt.status = status
        self.observe(status, retry_after)

    @property
    def timeout_seconds(self) -> float:
        return self.attempt.timeout

    @property
    def refused_before_entry(self) -> bool:
        return self.attempt.refused_before_entry

    def __call__(self) -> None:
        self.enter()

    def invoke[T](self, *, admit: Callable[[], None], operation: Callable[[], T]) -> T:
        self.attempt.refused_before_entry = False
        check_deadline()
        admit()
        try:
            self.enter()
        except ApiWaitLimitError, CallDeadlineError, RequestBudgetError, ToolAttemptLimitError:
            if not self.attempt.entered:
                self.attempt.refused_before_entry = True
            raise
        return operation()


def _require_transport_entry(attempt: _Attempt) -> None:
    if not attempt.entered:
        raise RequestPolicyError("transport") from None


class _RefuseRedirects(HTTPErrorProcessor):
    """Reject every 3xx before urllib inspects Location or dispatches another request."""

    def http_response(self, request: Request, response: HTTPResponse) -> HTTPResponse:
        if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
            raise HTTPError(
                request.full_url, response.status, "redirect refused", response.headers, response
            )
        return super().http_response(request, response)

    https_response = http_response


class _FramedHTTPHandler(HTTPHandler):
    def http_open(self, req: Request) -> HTTPResponse:  # noqa: V105 - urllib dispatches by scheme.
        return self.do_open(FramedHTTPConnection, req)


class _FramedHTTPSHandler(HTTPSHandler):
    # Keep the urllib handler's default TLS context and change only its response parser.
    _context: ssl.SSLContext

    def https_open(self, req: Request) -> HTTPResponse:  # noqa: V105 - urllib dispatches by scheme.
        return self.do_open(FramedHTTPSConnection, req, context=self._context)


class _AmbientProxyHandler(ProxyHandler):
    @override
    def proxy_open(self, req: Request, proxy: str, type: str) -> HTTPResponse | None:
        # Keep the same TLS and response handlers when skipping an ambient proxy.
        if urlsplit(req.full_url).hostname in LOOPBACK_HOSTS:
            return None
        return super().proxy_open(req, proxy, type)


def build_upstream_opener(*, proxy: ProxyHandler | None = None) -> OpenerDirector:
    """Use ambient proxies only for remote hosts unless the caller supplies a handler."""
    if proxy is None:
        proxy = _AmbientProxyHandler()
    return build_opener(proxy, _RefuseRedirects, _FramedHTTPHandler, _FramedHTTPSHandler)


_OPENER = build_upstream_opener()


def _open(request: Request, timeout: float) -> Any:
    return _OPENER.open(request, timeout=timeout)


def _redirect_reference(location: str) -> SplitResult:
    # http.client decodes header bytes as Latin-1; a URI reference is ASCII on the wire.
    if re.fullmatch(r"[!-~]+", location) is None:
        raise ValueError
    reference = urlsplit(location)
    if not _URI_PATH.fullmatch(reference.path) or not all(
        _URI_QUERY_FRAGMENT.fullmatch(part) for part in (reference.query, reference.fragment)
    ):
        raise ValueError
    return reference


def _normalized_http_host(host: str) -> str:
    if host.startswith("["):
        return IPv6Address(host[1:-1]).compressed
    # Validate decoded ASCII before folding case; Unicode mappings can collapse different hosts.
    decoded = unquote(host, errors="strict")
    if _REGISTERED_HOST.fullmatch(decoded) is None:
        raise ValueError
    return decoded.lower()


def _http_origin(url: SplitResult) -> tuple[str, str, int]:
    authority = _HTTP_AUTHORITY.fullmatch(url.netloc)
    default_port = _DEFAULT_HTTP_PORTS.get(url.scheme)
    if authority is None or default_port is None:
        raise ValueError
    port = url.port
    if port == 0:
        raise ValueError
    return url.scheme, _normalized_http_host(authority[1]), default_port if port is None else port


def _redirect_target(request_url: str, location: str) -> RedirectTarget:
    location = location.strip(" \t")  # Strip HTTP field-edge whitespace only (RFC 9110 §5.5).
    reference = _redirect_reference(location)
    if not reference.netloc and (
        reference.scheme or location.startswith("//") or ":" in reference.path.partition("/")[0]
    ):
        raise ValueError
    target = _http_origin(urlsplit(urljoin(request_url, location)))
    request = _http_origin(urlsplit(request_url))
    return "same_origin" if target == request else "different_origin"


def _cadsr_redirect_details(exc: HTTPError) -> CheckedErrorDetails:
    locations = exc.headers.get_all("Location", [])
    if not locations:
        return {}
    if len(locations) == 1:
        try:
            return {"redirectTarget": _redirect_target(exc.url, locations[0])}
        except ValueError:
            # The parsing error can contain target text. Only the withholding key survives.
            pass
    return {"withheld": ["redirectTarget"]}


def _error_detail(exc: HTTPError) -> str:
    """Read body text for internal classification only."""

    try:
        payload = read_progress(exc, 4096)
    except OSError, HTTPException:
        check_deadline()
        return ""
    return _error_payload(payload)


def _error_payload(payload: bytes) -> str:
    try:
        body = json.loads(payload.decode("utf-8"))
    except RecursionError:
        raise UpstreamUnavailableError(
            "The upstream error body exceeds JSON nesting limits."
        ) from None
    except ValueError:
        return ""
    return str(body.get("message") or "") if isinstance(body, dict) else ""


def _copy_bounded(
    response: Any, sink: BinaryIO, limit: int, label: str, bound: str, attempt: _Attempt
) -> tuple[str, int]:
    """Write the body to `sink`, refusing it past `limit` bytes; return its digest and size."""
    digest = hashlib.sha256()
    written = 0
    while chunk := response.read1(65536):
        written += len(chunk)
        if written > limit:
            # One chunk past the limit is read, so `reached` is a lower bound.
            attempt.failure = "too_large"
            raise UpstreamTooLargeError(
                f"{label} exceeded {limit} bytes ({bound})",
                bound=bound,
                limit=limit,
                reached=written,
            )
        digest.update(chunk)
        try:
            sink.write(chunk)
        except OSError as exc:
            attempt.failure = "local_io"
            attempt.error_type = type(exc).__name__
            if exc.errno == errno.ENOSPC:
                raise PlatformError(
                    "internal_error",
                    "Index storage is unavailable. Free space in the temporary directory or "
                    "set TMPDIR to a directory with enough space, then rerun index-build.",
                ) from None
            if exc.errno == errno.ENOSPC:
                raise PlatformError(
                    "internal_error",
                    "Index storage is unavailable. Free space in the temporary directory or "
                    "set TMPDIR to a directory with enough space, then rerun index-build.",
                ) from None
            raise
    return digest.hexdigest(), written


def _status_reason(status: int) -> str:
    """Use the standard reason, never the platform-controlled status line."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


def _http_date(value: str) -> datetime | None:
    """Validate the calendar at second 59; add a leap second only to the delay."""
    if not _HTTP_DATE.fullmatch(value):
        return None
    try:
        when = parsedate_to_datetime(value.replace(":60", ":59"))
    except TypeError, ValueError:
        return None
    return when.replace(tzinfo=UTC)  # The obsolete asctime form also means UTC.


def _retry_after_seconds(value: str | None) -> float | None:
    """The delay named by Retry-After, without shortening over-limit advice for a retry."""
    if not value:
        return None
    value = value.strip(" \t")
    if value.isascii() and value.isdecimal():
        return float(value)
    when = _http_date(value)
    if when is None:
        return None
    return max(0.0, (when - datetime.now(UTC)).total_seconds() + int(":60" in value))


def _overload_retry_limit(starts: ApiStarts) -> float:
    # Deadline-free operators hold no MCP slot and can use the ordinary retry cap.
    return starts.limits.min_pause if current_deadline() else MAX_RETRY_DELAY_SECONDS


def _check_retry_deadline(
    overload: UpstreamUnavailableError | None, attempts: int, delay: float = 0
) -> None:
    """Once an overload is known, expiry must not turn it into a partial graph."""
    if deadline := current_deadline():
        if overload is None:
            deadline.check(delay)
        elif deadline.remaining() <= delay:
            overload.details["attempts"] = attempts
            raise overload


def _echoed_advice(raw: str, seconds: float, redact: Callable[[str], str]) -> bool:
    # Numeric conversion can recreate a credential. Audit redacts strings, not numbers.
    rendered = compact(seconds)
    return redact(raw) != raw or redact(rendered) != rendered


def _retry_after_detail(value: str | None, redact: Callable[[str], str]) -> str | None:
    if not value:
        return None
    if value.isascii() and value.isdecimal():
        return None if _echoed_advice(value, float(value), redact) else value
    return value if redact(value) == value and _http_date(value) is not None else None


def _timed_out(failure: Exception) -> bool:
    return isinstance(failure, TimeoutError) or isinstance(
        getattr(failure, "reason", None), TimeoutError
    )


def _certificate_verification_failure(failure: Exception) -> bool:
    return isinstance(failure, ssl.SSLCertVerificationError) or (
        isinstance(failure, URLError) and isinstance(failure.reason, ssl.SSLCertVerificationError)
    )


def _unresolved_host(failure: Exception) -> bool:
    return isinstance(failure, socket.gaierror) or isinstance(
        getattr(failure, "reason", None), socket.gaierror
    )


def _transport_failure(exc: Exception) -> str:
    if _timed_out(exc):
        return "timeout"
    return "incomplete_body" if isinstance(exc, IncompleteRead) else "connection"


class HttpClient:
    """Read JSON, post JSON/forms, or read bounded export text under one base URL.

    `credentials` are headers sent on every request of this client and to no other host:
    every 3xx is refused without following Location, retrying or changing the method.
    `sleep` and `jitter` allow deterministic retry scheduling. Attempts are counted in
    the completion audit and reported through structured diagnostics.
    `user_agent` is required and is sent on every request of this client (A6.2b): no request
    goes out under urllib's own.
    """

    def __init__(
        self,
        base_url: str,
        *,
        label: str,
        user_agent: str,
        timeout_seconds: float,
        max_attempts: int,
        retry_backoff_seconds: float,
        max_response_bytes: int,
        size_bound: str,
        credentials: Mapping[str, str] | None = None,
        redact_values: tuple[str, ...] = (),
        request_policy: RequestPolicy | None = None,
        unresolved_hint: str = "",
        starts: ApiStarts | None = None,
    ) -> None:
        self.starts = starts or ApiStarts(None)
        self.unresolved_hint = unresolved_hint
        self.request_policy = (
            request_policy if request_policy is not None else current_request_policy()
        )
        self.base_url = base_url.rstrip("/")
        self.label = label
        self.timeout_seconds = timeout_seconds
        self.requested_max_attempts = max(1, max_attempts)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.max_response_bytes = max_response_bytes
        self.size_bound = size_bound
        self.credentials = dict(credentials or {})
        self.redact_values = redact_values
        self.user_agent = user_agent
        self.sleep: Callable[[float], None] = time.sleep
        self.jitter: Callable[[float, float], float] = random.uniform

    @property
    def surface(self) -> str:
        return self.label.lower()

    @property
    def max_attempts(self) -> int:
        """Effective ceiling for a request whose operation permits replay."""
        return min(self.requested_max_attempts, MAX_REPLAYABLE_ATTEMPTS)

    def _redact(self, text: str) -> str:
        """`text` without any credential, which a platform can echo in an error message."""

        for secret in (*self.credentials.values(), *self.redact_values):
            text = text.replace(secret, "[redacted]")
        return text

    def url(self, path: str, params: dict[str, Any] | None = None) -> str:
        """Build the exact encoded URL used by a request, without sending it."""

        query = ""
        if params:
            filtered = {key: value for key, value in params.items() if value is not None}
            query = "?" + urlencode(filtered, doseq=True) if filtered else ""
        return f"{self.base_url}{path}{query}"

    def _request(
        self,
        path: str,
        params: dict[str, Any] | None,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
    ) -> Request:
        headers = {"Accept": "application/json", **(headers or {}), **self.credentials}
        headers["User-Agent"] = self.user_agent
        if correlation_id := current_correlation_id():
            headers[CORRELATION_HEADER] = correlation_id
        # The base URL comes from Settings, which accepts only http and https.
        return Request(self.url(path, params), headers=headers, data=data)  # noqa: S310

    def _record(self, request: Request, attempt: _Attempt, elapsed: float) -> None:
        if not attempt.entered:
            return
        requested()
        emit(
            logger,
            logging.DEBUG,
            "upstream_request",
            surface=self.surface,
            method=request.get_method(),
            urlHash=hashed(self._redact(request.full_url.partition("?")[0]))["sha256"],
            status=attempt.status,
            failure=attempt.failure,
            attempt=attempt.number,
            **({"errorType": attempt.error_type} if attempt.error_type else {}),
            **({"apiWaitMs": attempt.wait_seconds * 1000} if attempt.wait_seconds else {}),
            elapsedMs=elapsed * 1000,
        )

    def _read(self, response: Any, path: str, attempt: _Attempt) -> Any:
        too_large = (
            f"{self.label} response for {path} exceeded {self.max_response_bytes} bytes "
            f"({self.size_bound})"
        )
        bound = {"bound": self.size_bound, "limit": self.max_response_bytes}
        declared_length = content_length(response)
        if declared_length > self.max_response_bytes:
            attempt.failure = "too_large"
            raise UpstreamTooLargeError(too_large, **bound, reached=declared_length)
        payload = read_progress(response, self.max_response_bytes + 1)
        if len(payload) > self.max_response_bytes:
            # Only one byte past the limit is read, so `reached` is a lower bound.
            attempt.failure = "too_large"
            raise UpstreamTooLargeError(too_large, **bound, reached=len(payload))
        if len(payload) < declared_length:
            # http.client returns a body cut short by a dropped connection without raising.
            raise IncompleteRead(payload, declared_length - len(payload))
        return payload

    def _parse(
        self,
        payload: bytes,
        path: str,
        attempt: _Attempt,
        json_response: bool,
        interpret: Callable[[bytes, int | None], None] | None,
    ) -> Any:
        try:
            if interpret:
                interpret(payload, attempt.status)
            if json_response:
                return parse_upstream_json(payload, f"{self.label} {path}")
            return payload.decode("utf-8")
        except UnicodeDecodeError:
            attempt.failure = "unusable_response"
            raise UpstreamUnavailableError(
                "The upstream text response is not UTF-8. Check the export URL.",
                surface=self.surface,
                attempts=attempt.number,
            ) from None
        except PlatformError as exc:
            attempt.failure = "unusable_response"
            details = dict(exc.details)
            if exc.code == "upstream_unavailable":
                details["attempts"] = attempt.number
            redacted = type(exc)(exc.code, self._redact(exc.message), **details)
        except Exception:
            # Whatever an interpretation raises, the request did not yield usable content.
            attempt.failure = "unusable_response"
            raise
        # Raised outside the handler, so that no chain holds the message as the platform
        # worded it: a platform can echo a header in its message.
        raise redacted

    def _http_failure(self, exc: HTTPError, path: str, attempt: _Attempt) -> Exception:
        """The failure an HTTP error status stands for: to retry, or to report as it is."""

        try:
            _require_transport_entry(attempt)
            self._observe_status(attempt, exc.code, exc.headers.get("Retry-After"))
            if self.surface == "cadsr" and (
                HTTPStatus.MULTIPLE_CHOICES <= exc.code < HTTPStatus.BAD_REQUEST
            ):
                # Only Location is needed for caDSR redirects; never read the redirect body.
                return self._status_failure(
                    exc.code, None, path, "", attempt, redirect=_cadsr_redirect_details(exc)
                )
            detail = _error_detail(exc)
        except UpstreamUnavailableError:
            raise UpstreamUnavailableError(
                "The upstream error body exceeds JSON nesting limits.",
                surface=self.surface,
                status=exc.code,
                attempts=attempt.number,
            ) from None
        finally:
            exc.close()
        return self._status_failure(exc.code, exc.headers.get("Retry-After"), path, detail, attempt)

    def _observe_status(self, attempt: _Attempt, status: int, retry_after: str | None) -> None:
        if status in _OVERLOAD:
            # Decide once at the headers, not from what remains after reading the body.
            advice = _retry_after_seconds(retry_after) or 0.0
            attempt.overload = status, retry_after
            # Never derive another client's countdown from an echoed credential.
            if not math.isfinite(advice) or _echoed_advice(retry_after or "", advice, self._redact):
                attempt.retryable = advice <= self.starts.limits.min_pause
                advice = 0.0
            else:
                attempt.retryable = advice <= _overload_retry_limit(self.starts)
            attempt.retry_at = self.starts.overload(advice)
            if advice > self.starts.limits.max_pause:
                emit(
                    logger,
                    logging.WARNING,
                    "api_pause_capped",
                    surface=self.surface,
                    requestedSeconds=advice,
                    appliedSeconds=self.starts.limits.max_pause,
                )

    def _status_failure(
        self,
        status: int,
        retry_after: str | None,
        path: str,
        detail: str,
        attempt: _Attempt,
        *,
        redirect: CheckedErrorDetails | None = None,
    ) -> Exception:
        reason = " ".join(part for part in (f"HTTP {status}", _status_reason(status)) if part)
        message = self._redact(f"{self.label} request failed for {path}: {reason}")
        if status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return _Transient(
                message,
                status=status,
                retry_after=retry_after,
                retryable=attempt.retryable,
                retry_at=attempt.retry_at,
            )
        return UpstreamRejectedError(
            message,
            body_message=self._redact(detail),
            surface=self.surface,
            status=status,
            attempts=attempt.number,
            **(redirect or {}),
        )

    def _require_finished(
        self, status: int, retry_after: str | None, path: str, attempt: _Attempt
    ) -> None:
        if status in _UNFINISHED:
            attempt.failure = "http_status"
            raise _Transient(
                self._redact(
                    f"{self.label} request failed for {path}: HTTP {status} "
                    f"{_status_reason(status)} is not a complete answer"
                ),
                status=status,
                retry_after=retry_after,
            )

    def _buffered(self, exchange: Exchange, path: str, attempt: _Attempt) -> bytes:
        # Older providers return headers with the body. Never restart a pause at body end.
        if attempt.status is None:
            attempt.status = exchange.status
            self._observe_status(attempt, exchange.status, exchange.headers.get("retry-after"))
        if HTTPStatus.MULTIPLE_CHOICES <= exchange.status < HTTPStatus.BAD_REQUEST:
            raise RequestPolicyError("authorization")
        self._require_finished(exchange.status, exchange.headers.get("retry-after"), path, attempt)
        if exchange.status >= HTTPStatus.BAD_REQUEST:
            attempt.failure = "http_status"
            try:
                detail = (
                    "" if exchange.body_state == "unreadable" else _error_payload(exchange.body)
                )
            except UpstreamUnavailableError:
                raise UpstreamUnavailableError(
                    "The upstream error body exceeds JSON nesting limits.",
                    surface=self.surface,
                    status=exchange.status,
                    attempts=attempt.number,
                ) from None
            raise self._status_failure(
                exchange.status, exchange.headers.get("retry-after"), path, detail, attempt
            )
        return exchange.body

    def _exchange(
        self,
        request: Request,
        path: str,
        attempt: _Attempt,
    ) -> Any:
        controlled = attempt.controlled
        try:
            attempt.timeout = self._request_timeout(controlled)
            if controlled is not None:
                on_start = _TransportStart(
                    partial(self._enter, attempt), attempt, partial(self._observe_status, attempt)
                )
                exchange = controlled.exchange(
                    timeout_seconds=attempt.timeout,
                    response_limit=self.max_response_bytes,
                    on_start=on_start,
                )
                return self._buffered(exchange, path, attempt)
            self._enter(attempt)
            with _open(request, attempt.timeout) as response:
                attempt.status = response.status
                self._require_finished(
                    response.status, response.headers.get("Retry-After"), path, attempt
                )
                return self._read(response, path, attempt)
        except HTTPError as exc:
            attempt.status, attempt.failure = exc.code, "http_status"
            failure = self._http_failure(exc, path, attempt)
        except (HTTPException, OSError) as exc:
            _require_transport_entry(attempt)
            attempt.failure = _transport_failure(exc)
            if _certificate_verification_failure(exc):
                attempt.error_type = ssl.SSLCertVerificationError.__name__
                failure = _Transient(
                    self._redact(
                        f"{self.label} request failed for {path}: TLS certificate "
                        "verification failed"
                    ),
                    retryable=False,
                )
            elif attempt.overload:
                # The controlled transport reported these headers before the body failed.
                failure = self._status_failure(*attempt.overload, path, "", attempt)
            elif isinstance(exc, HTTPException):
                failure = _Transient(
                    self._redact(f"{self.label} request failed for {path}: invalid HTTP response"),
                    timed_out=_timed_out(exc),
                )
            else:
                failure = _Transient(
                    self._redact(f"{self.label} request failed for {path}: transport failure"),
                    timed_out=_timed_out(exc),
                    unresolved=_unresolved_host(exc),
                )
        # Raised outside the handlers, so that no chain carries the failure as it came: an
        # HTTP status line can hold anything the platform chose to echo.
        raise failure

    def _request_timeout(self, controlled: ControlledRequest | None) -> float:
        deadline = current_deadline()
        if deadline is None:
            return self.timeout_seconds
        check_deadline()
        timeout = min(self.timeout_seconds, deadline.remaining())
        if timeout <= 0:
            if controlled is None:
                raise CallDeadlineError(deadline.attempts, self.surface, deadline.figures())
            check_deadline()
        return timeout

    def _attempt(
        self,
        request: Request,
        path: str,
        number: int,
        reject: Callable[[Any], str | None] | None,
        json_response: bool,
        interpret: Callable[[bytes, int | None], None] | None,
        controlled: ControlledRequest | None,
        overload: UpstreamUnavailableError | None,
    ) -> Any:
        attempt = _Attempt(number, controlled=controlled)
        started = time.monotonic()
        try:
            payload = self._parse(
                self._exchange(request, path, attempt),
                path,
                attempt,
                json_response,
                interpret,
            )
            reason = reject(payload) if reject else None
            if reason is not None:
                attempt.failure = "unusable_response"
                raise UpstreamUnavailableError(
                    self._redact(reason),
                    surface=self.surface,
                    status=attempt.status,
                    attempts=number,
                )
            return payload
        except CallDeadlineError, ApiWaitLimitError:
            attempt.failure = "deadline"
            if overload:
                overload.details["attempts"] = number if attempt.entered else number - 1
                raise overload from None
            if attempt.overload:
                # The headers arrived before the deadline, but the error body did not.
                raise self._status_failure(*attempt.overload, path, "", attempt) from None
            raise
        finally:
            self._record(request, attempt, time.monotonic() - started)

    def _enter(self, attempt: _Attempt) -> None:
        if attempt.entered:
            raise RequestPolicyError("accounting")
        delay = self._try_enter(attempt)
        deadline = current_deadline()
        while delay:
            try:
                if deadline:
                    deadline.check_attempt_limit()
                    deadline.check(delay)
                attempt.wait_seconds += self._sleep(attempt.controlled, delay)
                delay = self._try_enter(attempt)
            except CallDeadlineError:
                # Expiry at timeout refresh or charging still belongs to this API wait.
                if deadline:
                    raise ApiWaitLimitError.rate(deadline) from None
                raise

    def _try_enter(self, attempt: _Attempt) -> float:
        """Charge the start or capture the rate delay under the same lock."""
        with self.starts.lock:
            check_deadline()
            if budget := current_budget():
                budget.check_request()
            if pause := self.starts.pause():
                raise self._overload_error(pause)
            if delay := self.starts.delay():
                return delay
            self._charge(attempt)
            return 0.0

    def _charge(self, attempt: _Attempt) -> None:
        attempt.timeout = self._request_timeout(attempt.controlled)
        if deadline := current_deadline():
            deadline.request(self.surface)
        if budget := current_budget():
            budget.request()
        self.starts.record()
        attempt.entered = True

    @contextmanager
    def _api_call(self) -> Iterator[None]:
        if not self.starts.calls.acquire(blocking=False):
            with self.starts.lock:
                if pause := self.starts.pause():
                    raise self._overload_error(pause)
            raise ApiWaitLimitError(
                "bound_exceeded",
                f"Too many concurrent calls to {self.label}. Retry later.",
                bound="concurrent_api_calls",
                limit=self.starts.limits.max_calls,
                reached=self.starts.limits.max_calls,
            )
        try:
            yield
        finally:
            self.starts.calls.release()

    def _overload_error(self, remaining: float) -> ApiWaitLimitError:
        pause = max(1, math.ceil(remaining))
        unit = "second" if pause == 1 else "seconds"
        return ApiWaitLimitError(
            "upstream_unavailable",
            f"{self.label} paused after overload. Retry after {pause} {unit}.",
            surface=self.surface,
            retryAfter=str(pause),
        )

    def _sleep(self, controlled: ControlledRequest | None, delay: float) -> float:
        if controlled is not None:
            controlled.check_wait(delay)
        before = bounds.monotonic()
        if delay:
            self.sleep(delay)
        elapsed = bounds.monotonic() - before
        if controlled is not None:
            controlled.check_wait(0)
        return elapsed

    def _delay(self, failure: _Transient, attempts_left: int) -> float | None:
        """The wait before the next attempt, or None when the platform asks for too long."""

        if not attempts_left or not failure.retryable:
            return None
        backoff = min(self.retry_backoff_seconds, MAX_RETRY_DELAY_SECONDS)
        backoff *= self.jitter(MIN_BACKOFF_SHARE, 1.0)
        with self.starts.lock:
            pause = self.starts.pause()
        if failure.status in _OVERLOAD:
            limit = _overload_retry_limit(self.starts)
            named = max(pause, failure.retry_at - bounds.monotonic())
        elif pause:
            raise self._overload_error(pause)
        else:
            limit, named = MAX_RETRY_DELAY_SECONDS, _retry_after_seconds(failure.retry_after) or 0.0
        delay = max(named, backoff)
        return delay if delay <= limit else None

    def _unavailable(
        self, failure: _Transient, attempts: int, timeouts: int, last_http: dict[str, Any]
    ) -> UpstreamUnavailableError:
        """The error for a request that cannot be retried or kept failing.

        It is a timeout only when every one of the `attempts` timed out; otherwise the details
        carry those of the last HTTP failure, if there was one.
        """

        if timeouts == attempts:
            return UpstreamTimeoutError(
                failure.message,
                surface=self.surface,
                seconds=self.timeout_seconds,
                attempts=attempts,
            )
        message = failure.message
        if failure.unresolved and self.unresolved_hint:
            message = with_next_step(
                message, f"The host name did not resolve; {self.unresolved_hint}."
            )
        if "retryAfter" in last_http.get("withheld", []):
            message = with_next_step(
                message,
                "Retry timing is unavailable. Repeat the original call "
                "for updated server guidance.",
            )
        return UpstreamUnavailableError(
            message, surface=self.surface, attempts=attempts, **last_http
        )

    def _retry_wait(
        self,
        controlled: ControlledRequest | None,
        path: str,
        attempt: int,
        delay: float,
        reason: str,
        overload: UpstreamUnavailableError | None,
    ) -> None:
        if budget := current_budget():
            budget.check_request()
        if deadline := current_deadline():
            deadline.check_attempt_limit()
        _check_retry_deadline(overload, attempt, delay)
        emit(
            logger,
            logging.WARNING,
            "upstream_request_retry",
            surface=self.surface,
            pathHash=hashed(path)["sha256"],
            attempt=attempt,
            maxAttempts=self.max_attempts,
            requestedMaxAttempts=self.requested_max_attempts,
            delayMs=delay * 1000,
            reasonHash=hashed(reason)["sha256"],
        )
        self._sleep(controlled, delay)

    def get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        reject: Callable[[Any], str | None] | None = None,
        interpret: Callable[[bytes, int | None], None] | None = None,
    ) -> Any:
        """GET JSON, retrying eligible transport failures, HTTP 429 and HTTP 5xx.

        Every attempt is counted: the error reports the number of requests made. Whatever
        the platform answered is classified before it is returned. TLS certificate verification
        failures are terminal; retrying cannot make an untrusted peer trustworthy.
        A request-local reject callback may name unusable domain content. That terminal
        failure carries this response's status and actual attempt count.
        An explicit operation interpretation may raise a domain error before the shared
        parser; it cannot replace the content returned or disable common classification.
        """

        return self._run(self._request(path, params), path, reject=reject, interpret=interpret)

    def post_json(
        self,
        path: str,
        body: Any,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """POST JSON once; a failed match is not automatically replayed."""
        request = self._request(
            path,
            None,
            data=json.dumps(body, allow_nan=False).encode("utf-8"),
            headers={**(headers or {}), "Content-Type": "application/json"},
        )
        return self._run(request, path)

    def get_text(self, path: str) -> str:
        """Read an explicitly textual export listing with the same bounds and audit."""
        request = self._request(path, None, headers={"Accept": "text/html"})
        return self._run(request, path, json_response=False)

    def download(self, path: str, sink: BinaryIO, limit: int) -> tuple[str, str]:
        """Stream one bounded file once into a sink and return its content type and SHA-256."""
        request = self._request(path, None, headers={"Accept": "application/zip"})
        if self.request_policy is not None:
            with self.request_policy.request(request):
                raise RequestPolicyError("transport") from None
        attempt = _Attempt(1)
        started = time.monotonic()
        try:
            self._enter(attempt)
            with _open(request, self.timeout_seconds) as response:
                attempt.status = response.status
                self._require_finished(
                    response.status, response.headers.get("Retry-After"), path, attempt
                )
                digest, written = _copy_bounded(
                    response, sink, limit, f"{self.label} file {path}", self.size_bound, attempt
                )
                declared_length = content_length(response)
                if written < declared_length:
                    raise IncompleteRead(b"", declared_length - written)
                return response.headers.get_content_type(), digest
        except _Transient as failure:
            raise self._unavailable(failure, 1, 0, failure.http_details(self._redact)) from failure
        except (HTTPError, HTTPException, OSError) as exc:
            if attempt.failure == "local_io":
                raise
            attempt.failure = _transport_failure(exc)
            if isinstance(exc, HTTPError):
                attempt.status = exc.code
                exc.close()
        finally:
            self._record(request, attempt, time.monotonic() - started)
        raise UpstreamUnavailableError(
            self._redact(f"{self.label} file {path} could not be read in full"),
            surface=self.surface,
            status=attempt.status,
            attempts=1,
        )

    def post_form(
        self, path: str, fields: Mapping[str, str], *, accept: str, replay_safe: bool = False
    ) -> Any:
        """POST a form; only a caller with a documented safe operation may opt into replay."""
        request = self._request(
            path,
            None,
            data=urlencode(fields).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": accept},
        )
        return self._run(request, path, replay_safe=replay_safe)

    def _run(
        self,
        request: Request,
        path: str,
        *,
        reject: Callable[[Any], str | None] | None = None,
        json_response: bool = True,
        interpret: Callable[[bytes, int | None], None] | None = None,
        replay_safe: bool = False,
    ) -> Any:
        # A controlled policy may retain admission while the caller mutates its Request.
        # Retry eligibility and diagnostics describe the request before policy code can mutate it.
        observed_request = copy(request) if self.request_policy is not None else request
        max_attempts = (
            self.max_attempts if replay_safe or observed_request.get_method() == "GET" else 1
        )
        admission = (
            self.request_policy.request(request)
            if self.request_policy is not None
            else nullcontext()
        )
        with self._api_call(), admission as controlled:
            return self._retry(
                observed_request, path, reject, json_response, interpret, controlled, max_attempts
            )

    def _retry(
        self,
        request: Request,
        path: str,
        reject: Callable[[object], str | None] | None,
        json_response: bool,
        interpret: Callable[[bytes, int | None], None] | None,
        controlled: ControlledRequest | None,
        max_attempts: int,
    ) -> object:
        attempts = timeouts = 0
        last_http: dict[str, Any] = {}
        overload = None
        while True:
            attempts += 1
            try:
                return self._attempt(
                    request, path, attempts, reject, json_response, interpret, controlled, overload
                )
            except _Transient as failure:
                timeouts += failure.timed_out
                last_http = failure.http_details(self._redact) or last_http
                if failure.status in _OVERLOAD and overload is None:
                    overload = self._unavailable(failure, attempts, timeouts, last_http)
                _check_retry_deadline(overload, attempts)
                delay = self._delay(failure, max_attempts - attempts)
                if delay is None:
                    raise self._unavailable(failure, attempts, timeouts, last_http) from failure
                self._retry_wait(controlled, path, attempts, delay, failure.message, overload)
