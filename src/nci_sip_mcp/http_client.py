"""The one HTTP client for the upstream platforms (docs/implementation-plan.md section 3.4).

JSON API requests carry `Accept: application/json`; explicit export text requests ask for HTML.
Both carry the correlation identifier of the call in progress (M7.1). A 5xx, a 429 and connection
failures other than TLS certificate verification failures are retried with jittered backoff; a
429 waits the time the platform names, and no other 4xx is retried. Every entered attempt is
counted in the completion audit and reported through structured diagnostics. A response is
classified before it is returned: a failure masked as a success is an `upstream_unavailable` error
(`upstream.parse_upstream_json`).
A credential is sent only to the platform the client was made for, and appears in no log record,
error message or error detail (A7.5).
HTTP protocol and transport failures use server-owned wording, never upstream exception text.
Every 3xx is refused without following Location or retrying, so one response cannot dispatch
unaccounted redirect hops or reuse an earlier hop's timeout.
"""

from __future__ import annotations

import json
import logging
import random
import re
import socket
import ssl
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from copy import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import partial
from http import HTTPStatus
from http.client import HTTPException, HTTPResponse, IncompleteRead
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPErrorProcessor, Request, build_opener

from .audit import emit, hashed, requested
from .bounds import (
    CallDeadlineError,
    RequestBudgetError,
    check_deadline,
    current_budget,
    current_deadline,
)
from .errors import PlatformError, current_correlation_id, with_next_step
from .errors import RequestPolicyError as RequestPolicyError  # noqa: PLC0414 - public export.
from .errors import UpstreamError as UpstreamError  # noqa: PLC0414 - public export.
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

using_request_policy = _using_request_policy

logger = logging.getLogger(__name__)

# The existing HTTP-date alternatives (RFC 9110 section 5.6.7), matched in full
# for error metadata. Retry scheduling continues to use _retry_after_seconds.
_HTTP_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_HTTP_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_HTTP_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:(?:[0-5][0-9]|60)"
_HTTP_DATE = re.compile(
    rf"(?:{_HTTP_DAY}, [0-9]{{2}} {_HTTP_MONTH} [0-9]{{4}} {_HTTP_TIME} GMT"
    rf"|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), "
    rf"[0-9]{{2}}-{_HTTP_MONTH}-[0-9]{{2}} {_HTTP_TIME} GMT"
    rf"|{_HTTP_DAY} {_HTTP_MONTH} [ 0-9][0-9] {_HTTP_TIME} [0-9]{{4}})"
)

# Longest wait before a retry, whatever the backoff setting and attempt number. A platform that
# asks for a longer wait is not asked again by this call.
MAX_RETRY_DELAY_SECONDS = 60.0
# The header of the correlation identifier until a platform defines its own (A6.2a).
CORRELATION_HEADER = "X-Correlation-ID"
# A backoff is waited between this share of its length and all of it.
MIN_BACKOFF_SHARE = 0.5


class UpstreamUnavailableError(UpstreamError):
    """The platform could not be reached, or kept failing after the bounded retries."""


class UpstreamTimeoutError(UpstreamUnavailableError):
    """The platform did not answer within the timeout on any attempt."""


class UpstreamRejectedError(UpstreamError):
    """The platform refused the request with a status that a retry cannot change.

    empty_body is true only when the bounded error-body read succeeded with no bytes.
    """

    def __init__(
        self,
        message: str,
        /,
        *,
        empty_body: bool = False,
        body_message: str = "",
        **details: Any,  # sweep
    ) -> None:
        super().__init__(message, **details)  # sweep
        self.empty_body = empty_body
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
        timed_out: bool = False,  # sweep
        status: int | None = None,
        retry_after: str | None = None,
        retryable: bool = True,  # sweep
        unresolved: bool = False,  # sweep
    ) -> None:
        super().__init__(message)  # sweep
        self.message = message
        self.unresolved = unresolved
        self.timed_out = timed_out
        self.status = status
        self.retry_after = retry_after
        self.retryable = retryable

    def http_details(self, redact: Callable[[str], str]) -> dict[str, Any]:
        if self.status is None:  # sweep
            return {}  # sweep
        details: dict[str, Any] = {"status": self.status}  # sweep
        retry_after = _retry_after_detail(self.retry_after, redact)
        if retry_after is not None:  # sweep
            details["retryAfter"] = retry_after  # sweep
        elif self.retry_after is not None:  # sweep
            details["withheld"] = ["retryAfter"]  # sweep
        return details  # sweep


@dataclass(slots=True)  # sweep
class _Attempt:
    """One request in flight: its number, and what it turned out to be, for the record."""

    number: int
    status: int | None = None
    failure: str | None = None
    error_type: str | None = None
    entered: bool = False  # sweep
    refused_before_entry: bool = False  # sweep


@dataclass(frozen=True, slots=True)  # sweep
class _TransportStart:
    enter: Callable[[], None]
    attempt: _Attempt

    @property
    def refused_before_entry(self) -> bool:
        return self.attempt.refused_before_entry  # sweep

    def __call__(self) -> None:
        self.enter()  # sweep

    def invoke[T](self, *, admit: Callable[[], None], operation: Callable[[], T]) -> T:
        self.attempt.refused_before_entry = False  # sweep
        check_deadline()  # sweep
        admit()  # sweep
        try:
            self.enter()  # sweep
        except CallDeadlineError, RequestBudgetError:
            if not self.attempt.entered:  # sweep
                self.attempt.refused_before_entry = True  # sweep
            raise  # sweep
        return operation()  # sweep


def _require_transport_entry(controlled: ControlledRequest | None, attempt: _Attempt) -> None:
    if controlled is not None and not attempt.entered:  # sweep
        raise RequestPolicyError("transport") from None  # sweep


class _RefuseRedirects(HTTPErrorProcessor):
    """Reject every 3xx before urllib inspects Location or dispatches another request."""

    def http_response(self, request: Request, response: HTTPResponse) -> HTTPResponse:
        if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:  # sweep
            raise HTTPError(
                request.full_url, response.status, "redirect refused", response.headers, response
            )  # sweep
        return super().http_response(request, response)  # sweep

    https_response = http_response


_OPENER = build_opener(_RefuseRedirects)


def _open(request: Request, timeout: float) -> Any:
    # The request is built by `HttpClient`, from an http or https base URL.
    return _OPENER.open(request, timeout=timeout)  # sweep


def _error_detail(exc: HTTPError) -> tuple[str, bool]:
    """Read body text for internal classification only, and distinguish a proven empty body."""

    try:
        payload = _read_progress(exc, 4096)
    except OSError, HTTPException:
        check_deadline()  # sweep
        return "", False  # sweep
    return _error_payload(payload)  # sweep


def _error_payload(payload: bytes) -> tuple[str, bool]:
    try:
        body = json.loads(payload.decode("utf-8"))
    except RecursionError:
        raise UpstreamUnavailableError(
            "The upstream error body exceeds JSON nesting limits. Retry later."
        ) from None  # sweep
    except ValueError:
        return "", not payload  # sweep
    return (str(body.get("message") or "") if isinstance(body, dict) else ""), False  # sweep


def _read_progress(response: Any, limit: int) -> bytes:
    """Check after each progress read; a stalled read can overrun by its open-time timeout.

    That timeout is at most NCI_SIP_TIMEOUT_SECONDS (the match setting for matching).
    Connection-level refresh is deferred pending evidence of live mid-body stalls.
    """
    if current_deadline() is None:  # sweep
        return response.read(limit)  # sweep
    chunks: list[bytes] = []
    remaining = limit
    while remaining:
        chunk = response.read1(min(65536, remaining))
        check_deadline()  # sweep
        if not chunk:  # sweep
            break
        chunks.append(chunk)  # sweep
        remaining -= len(chunk)
    return b"".join(chunks)  # sweep


def _status_reason(status: int) -> str:
    """Use the standard reason, never the platform-controlled status line."""
    try:
        return HTTPStatus(status).phrase  # sweep
    except ValueError:
        return ""  # sweep


def _retry_after_seconds(value: str | None) -> float | None:
    """The wait a Retry-After header names, in its seconds or HTTP-date form, or None."""

    value = (value or "").strip()  # sweep
    if value.isdecimal():
        return float(value)  # sweep
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None  # sweep
    if when.tzinfo is None:  # sweep
        # HTTP's obsolete asctime form implies UTC (RFC 9110 section 5.6.7).
        # Other zone-less email dates are not HTTP dates.
        asctime = r"[A-Z][a-z]{2} [A-Z][a-z]{2} [ 0-9][0-9] [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4}"
        if not re.fullmatch(asctime, value):  # sweep
            return None  # sweep
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())  # sweep


def _retry_after_detail(value: str | None, redact: Callable[[str], str]) -> str | None:
    if not value or redact(value) != value:  # sweep
        return None  # sweep
    if value.isascii() and value.isdecimal():  # sweep
        return value  # sweep
    if _HTTP_DATE.fullmatch(value) is None:  # sweep
        return None  # sweep
    try:
        # Validate the calendar without computing a delay. datetime cannot represent an
        # RFC 9110 leap second; validate that instant's other fields at second 59 instead.
        parsedate_to_datetime(value.replace(":60", ":59"))  # sweep
    except TypeError, ValueError:
        return None  # sweep
    return value  # sweep


def _timed_out(failure: Exception) -> bool:
    return isinstance(failure, TimeoutError) or isinstance(
        getattr(failure, "reason", None), TimeoutError
    )  # sweep


def _certificate_verification_failure(failure: Exception) -> bool:
    return isinstance(failure, ssl.SSLCertVerificationError) or (
        isinstance(failure, URLError)
        and isinstance(failure.reason, ssl.SSLCertVerificationError)  # sweep
    )  # sweep


def _unresolved_host(failure: Exception) -> bool:
    return isinstance(failure, socket.gaierror) or isinstance(
        getattr(failure, "reason", None), socket.gaierror
    )  # sweep


def _transport_failure(exc: Exception) -> str:
    if _timed_out(exc):
        return "timeout"  # sweep
    return "incomplete_body" if isinstance(exc, IncompleteRead) else "connection"  # sweep


def _declared_length(response: Any) -> int:
    """The Content-Length of a response, or 0 when none applies."""

    # http.client ignores Content-Length for a chunked body, and so does this.
    if response.headers.get("Transfer-Encoding", "").lower() == "chunked":  # sweep
        return 0  # sweep
    try:
        return int(response.headers.get("Content-Length") or 0)  # sweep
    except ValueError:
        return 0  # sweep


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
    ) -> None:
        self.unresolved_hint = unresolved_hint
        self.request_policy = (
            request_policy if request_policy is not None else current_request_policy()  # sweep
        )
        self.base_url = base_url.rstrip("/")
        self.label = label
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max(1, max_attempts)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.max_response_bytes = max_response_bytes
        self.size_bound = size_bound
        self.credentials = dict(credentials or {})  # sweep
        self.redact_values = redact_values
        self.user_agent = user_agent
        self.sleep: Callable[[float], None] = time.sleep
        self.jitter: Callable[[float, float], float] = random.uniform

    @property
    def surface(self) -> str:
        return self.label.lower()  # sweep

    def _redact(self, text: str) -> str:
        """`text` without any credential, which a platform can echo in an error message."""

        for secret in (*self.credentials.values(), *self.redact_values):
            text = text.replace(secret, "[redacted]")
        return text  # sweep

    def url(self, path: str, params: dict[str, Any] | None = None) -> str:
        """Build the exact encoded URL used by a request, without sending it."""

        query = ""
        if params:
            filtered = {key: value for key, value in params.items() if value is not None}  # sweep
            query = "?" + urlencode(filtered, doseq=True) if filtered else ""  # sweep
        return f"{self.base_url}{path}{query}"  # sweep

    def _request(
        self,
        path: str,
        params: dict[str, Any] | None,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
    ) -> Request:
        headers = {"Accept": "application/json", **(headers or {}), **self.credentials}  # sweep
        headers["User-Agent"] = self.user_agent  # sweep
        if correlation_id := current_correlation_id():
            headers[CORRELATION_HEADER] = correlation_id
        # The base URL comes from Settings, which accepts only http and https.
        return Request(self.url(path, params), headers=headers, data=data)  # noqa: S310  # sweep

    def _record(self, request: Request, attempt: _Attempt, elapsed: float) -> None:
        requested()  # sweep
        emit(
            logger,
            logging.DEBUG,
            "upstream_request",
            surface=self.surface,
            method=request.get_method(),
            urlHash=hashed(self._redact(request.full_url.partition("?")[0]))["sha256"],  # sweep
            status=attempt.status,
            failure=attempt.failure,
            attempt=attempt.number,
            **({"errorType": attempt.error_type} if attempt.error_type else {}),  # sweep
            elapsedMs=elapsed * 1000,
        )  # sweep

    def _read(self, response: Any, path: str, attempt: _Attempt) -> Any:
        too_large = (
            f"{self.label} response for {path} exceeded {self.max_response_bytes} bytes "
            f"({self.size_bound})"
        )
        bound = {"bound": self.size_bound, "limit": self.max_response_bytes}  # sweep
        declared_length = _declared_length(response)
        if declared_length > self.max_response_bytes:  # sweep
            attempt.failure = "too_large"
            raise UpstreamTooLargeError(too_large, **bound, reached=declared_length)  # sweep
        payload = _read_progress(response, self.max_response_bytes + 1)
        if len(payload) > self.max_response_bytes:  # sweep
            # Only one byte past the limit is read, so `reached` is a lower bound.
            attempt.failure = "too_large"
            raise UpstreamTooLargeError(too_large, **bound, reached=len(payload))  # sweep
        if len(payload) < declared_length:  # sweep
            # http.client returns a body cut short by a dropped connection without raising.
            raise IncompleteRead(payload, declared_length - len(payload))  # sweep
        return payload  # sweep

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
                interpret(payload, attempt.status)  # sweep
            if json_response:
                return parse_upstream_json(payload, f"{self.label} {path}")  # sweep
            return payload.decode("utf-8")  # sweep
        except UnicodeDecodeError:
            attempt.failure = "unusable_response"
            raise UpstreamUnavailableError(
                "The upstream text response is not UTF-8. Check the export URL.",
                surface=self.surface,
                attempts=attempt.number,
            ) from None  # sweep
        except PlatformError as exc:
            attempt.failure = "unusable_response"
            details = dict(exc.details)
            if exc.code == "upstream_unavailable":  # sweep
                details["attempts"] = attempt.number  # sweep
            redacted = type(exc)(exc.code, self._redact(exc.message), **details)
        except Exception:
            # Whatever an interpretation raises, the request did not yield usable content.
            attempt.failure = "unusable_response"
            raise  # sweep
        # Raised outside the handler, so that no chain holds the message as the platform
        # worded it: a platform can echo a header in its message.
        raise redacted  # sweep

    def _http_failure(
        self,
        exc: HTTPError,
        path: str,
        attempt: _Attempt,
        controlled: ControlledRequest | None = None,
    ) -> Exception:
        """The failure an HTTP error status stands for: to retry, or to report as it is."""

        try:
            _require_transport_entry(controlled, attempt)  # sweep
            detail, empty_body = _error_detail(exc)
        except UpstreamUnavailableError:
            raise UpstreamUnavailableError(
                "The upstream error body exceeds JSON nesting limits. Retry later.",
                surface=self.surface,
                status=exc.code,
                attempts=attempt.number,
            ) from None  # sweep
        finally:
            exc.close()  # sweep
        return self._status_failure(
            exc.code,
            exc.headers.get("Retry-After"),
            path,
            detail,
            empty_body,
            attempt,  # sweep
        )  # sweep

    def _status_failure(
        self,
        status: int,
        retry_after: str | None,
        path: str,
        detail: str,
        empty_body: bool,
        attempt: _Attempt,
    ) -> Exception:
        reason = " ".join(part for part in (f"HTTP {status}", _status_reason(status)) if part)
        message = self._redact(f"{self.label} request failed for {path}: {reason}")
        if (
            status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        ):  # sweep
            return _Transient(message, status=status, retry_after=retry_after)  # sweep
        return UpstreamRejectedError(
            message,
            empty_body=empty_body,
            body_message=self._redact(detail),
            surface=self.surface,
            status=status,
            attempts=attempt.number,
        )  # sweep

    def _buffered(self, exchange: Exchange, path: str, attempt: _Attempt) -> bytes:
        attempt.status = exchange.status
        if HTTPStatus.MULTIPLE_CHOICES <= exchange.status < HTTPStatus.BAD_REQUEST:  # sweep
            raise RequestPolicyError("authorization")  # sweep
        if exchange.status >= HTTPStatus.BAD_REQUEST:  # sweep
            attempt.failure = "http_status"
            try:
                detail, empty = (
                    ("", False)  # sweep
                    if exchange.body_state == "unreadable"  # sweep
                    else _error_payload(exchange.body)
                )
            except UpstreamUnavailableError:
                raise UpstreamUnavailableError(
                    "The upstream error body exceeds JSON nesting limits. Retry later.",
                    surface=self.surface,
                    status=exchange.status,
                    attempts=attempt.number,
                ) from None  # sweep
            raise self._status_failure(
                exchange.status,
                exchange.headers.get("retry-after"),
                path,
                detail,
                empty,
                attempt,  # sweep
            )  # sweep
        return exchange.body  # sweep

    def _exchange(
        self,
        request: Request,
        path: str,
        attempt: _Attempt,
        controlled: ControlledRequest | None = None,
    ) -> Any:
        try:
            timeout = self._request_timeout(controlled)
            if controlled is not None:  # sweep
                response_limit = self.max_response_bytes
                on_start = _TransportStart(partial(self._enter, attempt), attempt)
                exchange = controlled.exchange(
                    timeout_seconds=timeout, response_limit=response_limit, on_start=on_start
                )
                return self._buffered(exchange, path, attempt)  # sweep
            self._enter(attempt)  # sweep
            with _open(request, timeout) as response:
                attempt.status = response.status
                return self._read(response, path, attempt)  # sweep
        except HTTPError as exc:
            attempt.status, attempt.failure = exc.code, "http_status"
            failure = self._http_failure(exc, path, attempt, controlled)
        except HTTPException as exc:
            _require_transport_entry(controlled, attempt)  # sweep
            attempt.failure = _transport_failure(exc)
            failure = _Transient(
                self._redact(f"{self.label} request failed for {path}: invalid HTTP response"),
                timed_out=_timed_out(exc),
            )
        except OSError as exc:
            _require_transport_entry(controlled, attempt)  # sweep
            attempt.failure = _transport_failure(exc)
            if _certificate_verification_failure(exc):
                attempt.error_type = ssl.SSLCertVerificationError.__name__
                failure = _Transient(
                    self._redact(
                        f"{self.label} request failed for {path}: TLS certificate "
                        "verification failed"
                    ),
                    retryable=False,  # sweep
                )
            else:
                failure = _Transient(
                    self._redact(f"{self.label} request failed for {path}: transport failure"),
                    timed_out=_timed_out(exc),
                    unresolved=_unresolved_host(exc),
                )
        # Raised outside the handlers, so that no chain carries the failure as it came: an
        # HTTP status line can hold anything the platform chose to echo.
        raise failure  # sweep

    def _request_timeout(self, controlled: ControlledRequest | None) -> float:
        deadline = current_deadline()
        if deadline is None:  # sweep
            return self.timeout_seconds  # sweep
        check_deadline()  # sweep
        timeout = min(self.timeout_seconds, deadline.remaining())
        if timeout <= 0:  # sweep
            if controlled is None:  # sweep
                raise CallDeadlineError(
                    deadline.attempts, self.surface, deadline.figures()
                )  # sweep
            check_deadline()  # sweep
        return timeout  # sweep

    def _attempt(
        self,
        request: Request,
        path: str,
        number: int,
        reject: Callable[[Any], str | None] | None,
        json_response: bool,
        interpret: Callable[[bytes, int | None], None] | None,
        controlled: ControlledRequest | None = None,
    ) -> Any:
        attempt = _Attempt(number)
        started = time.monotonic()
        try:
            payload = self._parse(
                self._exchange(request, path, attempt, controlled),
                path,
                attempt,
                json_response,
                interpret,
            )
            reason = reject(payload) if reject else None
            if reason is not None:  # sweep
                attempt.failure = "unusable_response"
                raise UpstreamUnavailableError(
                    self._redact(reason),
                    surface=self.surface,
                    status=attempt.status,
                    attempts=number,
                )  # sweep
            return payload  # sweep
        except CallDeadlineError:
            attempt.failure = "deadline"
            raise  # sweep
        finally:
            if attempt.entered:
                self._record(request, attempt, time.monotonic() - started)  # sweep

    def _enter(self, attempt: _Attempt) -> None:
        if attempt.entered:
            raise RequestPolicyError("accounting")  # sweep
        check_deadline()  # sweep
        budget = current_budget()
        if budget is not None:  # sweep
            budget.check_request()  # sweep
        if deadline := current_deadline():
            deadline.request(self.surface)  # sweep
        if budget is not None:  # sweep
            budget.request()  # sweep
        attempt.entered = True  # sweep

    def _delay(self, attempt: int, failure: _Transient) -> float | None:
        """The wait before the next attempt, or None when the platform asks for too long."""

        if not failure.retryable:  # sweep
            return None  # sweep
        backoff = min(self.retry_backoff_seconds * 2 ** (attempt - 1), MAX_RETRY_DELAY_SECONDS)
        backoff *= self.jitter(MIN_BACKOFF_SHARE, 1.0)
        named = _retry_after_seconds(failure.retry_after)
        if named is None:  # sweep
            return backoff  # sweep
        return None if named > MAX_RETRY_DELAY_SECONDS else max(named, backoff)  # sweep

    def _unavailable(
        self, failure: _Transient, attempts: int, timeouts: int, last_http: dict[str, Any]
    ) -> UpstreamUnavailableError:
        """The error for a request that cannot be retried or kept failing.

        It is a timeout only when every one of the `attempts` timed out; otherwise the details
        carry those of the last HTTP failure, if there was one.
        """

        if timeouts == attempts:  # sweep
            return UpstreamTimeoutError(
                failure.message,
                surface=self.surface,
                seconds=self.timeout_seconds,
                attempts=attempts,
            )  # sweep
        message = failure.message
        if failure.unresolved and self.unresolved_hint:  # sweep
            message = with_next_step(
                message, f"The host name did not resolve; {self.unresolved_hint}."
            )
        if "retryAfter" in last_http.get("withheld", []):  # sweep
            message = with_next_step(
                message,
                "Retry timing is unavailable. Repeat the original call "
                "for updated server guidance.",
            )
        return UpstreamUnavailableError(
            message, surface=self.surface, attempts=attempts, **last_http
        )  # sweep

    def _wait(self, path: str, attempt: int, delay: float, reason: str) -> None:
        emit(
            logger,
            logging.WARNING,
            "upstream_request_retry",
            surface=self.surface,
            pathHash=hashed(path)["sha256"],  # sweep
            attempt=attempt,
            maxAttempts=self.max_attempts,
            delayMs=delay * 1000,
            reasonHash=hashed(reason)["sha256"],  # sweep
        )  # sweep
        if delay:
            self.sleep(delay)  # sweep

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

        return self._run(
            self._request(path, params), path, reject=reject, interpret=interpret
        )  # sweep

    def post_json(
        self,
        path: str,
        body: Any,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """POST JSON; every transport retry sends the identical body and headers."""
        request = self._request(
            path,
            None,
            data=json.dumps(body, allow_nan=False).encode("utf-8"),  # sweep
            headers={**(headers or {}), "Content-Type": "application/json"},  # sweep
        )
        return self._run(request, path)  # sweep

    def get_text(self, path: str) -> str:
        """Read an explicitly textual export listing with the same bounds and audit."""
        request = self._request(path, None, headers={"Accept": "text/html"})  # sweep
        return self._run(request, path, json_response=False)  # sweep

    def post_form(self, path: str, fields: Mapping[str, str], *, accept: str) -> Any:
        """POST an encoded form for a JSON response; retries preserve its exact bytes."""
        request = self._request(
            path,
            None,
            data=urlencode(fields).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": accept,
            },  # sweep
        )
        return self._run(request, path)  # sweep

    def _run(
        self,
        request: Request,
        path: str,
        *,
        reject: Callable[[Any], str | None] | None = None,
        json_response: bool = True,  # sweep
        interpret: Callable[[bytes, int | None], None] | None = None,
    ) -> Any:
        # A controlled policy may retain admission while the caller mutates its Request.
        # Attempt diagnostics describe the original request, as the transport snapshot does.
        observed_request = copy(request) if self.request_policy is not None else request  # sweep
        admission = (
            self.request_policy.request(request)
            if self.request_policy is not None  # sweep
            else nullcontext()
        )
        with admission as controlled:
            return self._retry(
                observed_request, path, reject, json_response, interpret, controlled
            )  # sweep

    def _retry(
        self,
        request: Request,
        path: str,
        reject: Callable[[object], str | None] | None,
        json_response: bool,
        interpret: Callable[[bytes, int | None], None] | None,
        controlled: ControlledRequest | None,
    ) -> object:
        attempts = timeouts = 0
        last_http: dict[str, Any] = {}
        while True:  # sweep
            attempts += 1
            try:
                return self._attempt(
                    request, path, attempts, reject, json_response, interpret, controlled
                )  # sweep
            except _Transient as failure:
                check_deadline()  # sweep
                timeouts += failure.timed_out
                last_http = failure.http_details(self._redact) or last_http  # sweep
                delay = self._delay(attempts, failure)
                if attempts >= self.max_attempts or delay is None:  # sweep
                    raise self._unavailable(
                        failure, attempts, timeouts, last_http
                    ) from failure  # sweep
                if deadline := current_deadline():
                    deadline.check(delay)  # sweep
                self._retry_wait(controlled, path, attempts, delay, failure.message)  # sweep

    def _retry_wait(
        self,
        controlled: ControlledRequest | None,
        path: str,
        attempt: int,
        delay: float,
        message: str,
    ) -> None:
        if controlled is not None:  # sweep
            controlled.check_wait(delay)  # sweep
        self._wait(path, attempt, delay, message)  # sweep
        if controlled is not None:  # sweep
            controlled.check_wait(0)  # sweep
